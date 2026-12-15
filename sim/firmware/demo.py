"""Demo firmware: the bring-up sequence a console firmware runs, against the board.

Sequence: boot -> GPIO22 (USB mux SEL) high -> SD card init + read a ROM
header -> PSRAM write/read-back -> TMDS toggle on the DVI pins -> USB host:
enumerate and poll the gamepads.

Every pin number comes from :data:`PIN_CONFIG` (the firmware's own build
config), never from the netlist, so a board whose wiring differs from what
the firmware was built for fails here the way real hardware would.

Models of the devices the firmware talks to (SD card, PSRAM, USB mux, hub,
HDMI sink) are written by other modules. The demo looks for them in the
board circuit only to explain a failure ("no SD card model in the
circuit"); the bus traffic always runs on the real nets.

Use::

    results = []
    attach(chip, main, results=results)       # sim.firmware.api.attach
    circuit.transient(...)
    for r in results: print(r)
"""

from __future__ import annotations

import re

from sim.firmware.api import GPIO_FUNC_SPI, GPIO_OUT, Pico, pio0

#: Firmware build config: Murmulator 1 pinout as used by pico-infonesPlus
#: HW_CONFIG 12 (SD on SPI0 2-5, DVI 6-13 with CK on 6/7, PSRAM PIO on 18-21),
#: plus this board's USB mux select patch on GPIO22. [verify against the
#: infonesPlus CMakeLists / murmulator defines before relying on it]
PIN_CONFIG = {
    "name": "Murmulator 1 / infonesPlus HW_CONFIG 12",
    "usb_sel": 22,                                     # high = FE1.1s hub (gamepads)
    "sd": {"spi": 0, "sck": 2, "mosi": 3, "miso": 4, "cs": 5},
    "dvi": {"clk_n": 6, "clk_p": 7, "d0_n": 8, "d0_p": 9,
            "d1_n": 10, "d1_p": 11, "d2_n": 12, "d2_p": 13},
    "psram": {"cs": 18, "sck": 19, "mosi": 20, "miso": 21},
    "dvi_drive_mA": 4,                                 # pad drive for the TMDS pins [verify]
}

SD_INIT_HZ, SD_RUN_HZ = 400e3, 12.5e6     # SD spec: <= 400 kHz until ACMD41 done
PSRAM_HZ = 25e6                            # 0x03 read allowed up to 33 MHz (APS6404L DS)
TMDS_PERIOD = 1e-6                         # s per word: DC levels only, not 252 MHz
PSRAM_TEST_ADDR = 0x001000
PSRAM_PATTERN = bytes([0xA5, 0x5A, 0x00, 0xFF, 0x12, 0x34, 0x56, 0x78])


def _find(pico: Pico, pattern: str) -> list:
    """Models in the chip's circuit whose class name matches ``pattern`` (regex, no case)."""
    ckt = getattr(pico.chip, "circuit", None)
    if ckt is None:
        return []
    rx = re.compile(pattern, re.I)
    return [p for p in ckt.parts.values() if rx.search(type(p).__name__)]


class Results(list):
    """List of ``{"step", "status": PASS/FAIL/INFO, "detail"}`` rows."""

    def add(self, step: str, ok: bool | None, detail: str = "") -> bool:
        self.append({"step": step, "status": "INFO" if ok is None else ("PASS" if ok else "FAIL"),
                     "detail": detail})
        return bool(ok)


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------
def usb_mux_select(pico: Pico, cfg: dict, res: Results):
    k = cfg["usb_sel"]
    pico.gpio_init(k)
    pico.gpio_set_dir(k, GPIO_OUT)
    pico.gpio_put(k, 1)
    yield from pico.sleep_us(10)
    v = pico.pad_voltage(k)
    res.add("GPIO22 USB_SEL high", pico.gpio_get(k) == 1 and v > 2.62,
            f"GPIO{k} pad {v:.3f} V")
    mux = _find(pico, r"fsusb42")
    res.add("USB mux model", None, f"{type(mux[0]).__name__} found" if mux else
            "no FSUSB42 model in circuit")


def _sd_cmd(pico, spi, idx, arg, crc=0x01, extra=0):
    """Send one SD command with CS already low; returns (R1, following bytes)."""
    frame = bytes([0x40 | idx, (arg >> 24) & 0xFF, (arg >> 16) & 0xFF, (arg >> 8) & 0xFF,
                   arg & 0xFF, crc])
    rx = yield from pico.spi_write_read_blocking(spi, frame + b"\xff" * (8 + extra))
    for k in range(6, len(rx)):
        if rx[k] != 0xFF:
            return rx[k], rx[k + 1:]
    return 0xFF, b""


def _sd_command(pico, spi, cs, idx, arg, crc=0x01, extra=0):
    """CS low, command, CS high plus 8 clocks."""
    pico.gpio_put(cs, 0)
    r1, tail = yield from _sd_cmd(pico, spi, idx, arg, crc, extra)
    pico.gpio_put(cs, 1)
    yield from pico.spi_write_blocking(spi, b"\xff")
    return r1, tail


def sd_read_header(pico: Pico, cfg: dict, res: Results, lba: int = 0, full_block=False):
    sd = cfg["sd"]
    spi, cs = sd["spi"], sd["cs"]
    model = _find(pico, r"sd.?card")
    if not model:
        res.add("SD card model", False, "no SD card model in circuit (J3 socket empty)")
    pico.spi_init(spi, SD_INIT_HZ)
    for k in (sd["sck"], sd["mosi"], sd["miso"]):
        pico.gpio_set_function(k, GPIO_FUNC_SPI)
    pico.gpio_pull_up(sd["miso"])                     # DO is open between responses
    pico.gpio_init(cs)
    pico.gpio_set_dir(cs, GPIO_OUT)
    pico.gpio_put(cs, 1)
    yield from pico.sleep_ms(1)                       # >= 1 ms after VDD (SD spec 6.4.1)
    yield from pico.spi_write_blocking(spi, b"\xff" * 10)   # >= 74 clocks, CS high
    r1, _ = yield from _sd_command(pico, spi, cs, 0, 0, 0x95)
    if not res.add("SD CMD0 -> idle", r1 == 0x01, f"R1=0x{r1:02X}"):
        return None
    r1, r7 = yield from _sd_command(pico, spi, cs, 8, 0x1AA, 0x87, extra=4)
    v2 = r1 == 0x01 and len(r7) >= 4 and r7[3] == 0xAA
    res.add("SD CMD8 (v2 card)", v2, f"R1=0x{r1:02X} R7={bytes(r7[:4]).hex()}")
    r1 = 0xFF
    for _ in range(50):
        yield from _sd_command(pico, spi, cs, 55, 0)
        r1, _ = yield from _sd_command(pico, spi, cs, 41, 0x40000000 if v2 else 0)
        if r1 == 0x00:
            break
        yield from pico.sleep_us(100)
    if not res.add("SD ACMD41 ready", r1 == 0x00, f"R1=0x{r1:02X}"):
        return None
    r1, ocr = yield from _sd_command(pico, spi, cs, 58, 0, extra=4)
    sdhc = len(ocr) >= 1 and bool(ocr[0] & 0x40)
    res.add("SD CMD58 OCR", r1 == 0x00, f"OCR={bytes(ocr[:4]).hex()} {'SDHC' if sdhc else 'SDSC'}")
    real = pico.spi_set_baudrate(spi, SD_RUN_HZ)
    pico.gpio_put(cs, 0)
    r1, tail = yield from _sd_cmd(pico, spi, 17, lba if sdhc else lba * 512)
    data = b""
    if r1 == 0x00:
        buf = bytes(tail)
        for _ in range(32):                           # wait for the 0xFE start token
            if 0xFE in buf:
                data = buf[buf.index(0xFE) + 1:]
                break
            buf = yield from pico.spi_read_blocking(spi, 0xFF, 8)
        need = 514 if full_block else 16
        if 0xFE in buf or data:
            more = yield from pico.spi_read_blocking(spi, 0xFF, max(0, need - len(data)))
            data = (data + more)[:need]
    pico.gpio_put(cs, 1)                              # header only: abort the block
    yield from pico.spi_write_blocking(spi, b"\xff")
    if not res.add("SD CMD17 read block", len(data) >= 16,
                   f"LBA {lba}, R1=0x{r1:02X}, {len(data)} bytes at {real / 1e6:.2f} MHz"):
        return None
    h = data[:16]
    if h[:4] == b"NES\x1a":
        mapper = (h[6] >> 4) | (h[7] & 0xF0)
        res.add("ROM header (iNES)", True, f"PRG {h[4] * 16} KB, CHR {h[5] * 8} KB, "
                f"mapper {mapper}")
    else:
        res.add("ROM header (iNES)", None, f"no iNES magic at LBA {lba}: {h[:8].hex(' ')}")
    return h


def psram_test(pico: Pico, cfg: dict, res: Results):
    ps = cfg["psram"]
    if not _find(pico, r"aps6404"):
        res.add("PSRAM model", False, "no APS6404L model in circuit")
    h = pico.pio_spi_init(pio0, ps["sck"], ps["mosi"], ps["miso"], ps["cs"], freq=PSRAM_HZ)
    yield from pico.sleep_us(200)                     # > 150 us power-up (APS6404L DS)
    yield from pico.pio_spi_transfer(h, b"\x66")
    yield from pico.pio_spi_transfer(h, b"\x99")
    yield from pico.sleep_us(1)
    rid = yield from pico.pio_spi_transfer(h, b"\x9f\x00\x00\x00\x00\x00")
    mf, kgd = (rid[4], rid[5]) if len(rid) >= 6 else (None, None)
    ok_id = mf == 0x0D and kgd == 0x5D
    res.add("PSRAM read ID", ok_id, f"MF 0x{mf or 0:02X} KGD 0x{kgd or 0:02X} "
            f"(expect 0x0D 0x5D)")
    a = PSRAM_TEST_ADDR.to_bytes(3, "big")
    yield from pico.pio_spi_transfer(h, b"\x02" + a + PSRAM_PATTERN)
    rd = yield from pico.pio_spi_transfer(h, b"\x03" + a + b"\x00" * len(PSRAM_PATTERN))
    back = bytes(rd[4:])
    res.add("PSRAM write/read-back", back == PSRAM_PATTERN,
            f"wrote {PSRAM_PATTERN.hex()} read {back.hex()}; MISO misreads {h.misreads}")


def tmds_toggle(pico: Pico, cfg: dict, res: Results, n_words: int = 8):
    d = cfg["dvi"]
    lanes = [("CK", d["clk_p"], d["clk_n"]), ("D0", d["d0_p"], d["d0_n"]),
             ("D1", d["d1_p"], d["d1_n"]), ("D2", d["d2_p"], d["d2_n"])]
    gpios = [g for _, p, n in lanes for g in (p, n)]
    for g in gpios:
        pico.gpio_set_drive_strength(g, cfg.get("dvi_drive_mA", 4))
    words = []
    for k in range(n_words):
        bit = k & 1
        words.append(sum(((bit << 0) | ((1 - bit) << 1)) << (2 * i) for i in range(4)))
    samples = yield from pico.pio_out_pattern(pio0, gpios, words, TMDS_PERIOD)
    ok_all = True
    for i, (lane, p, n) in enumerate(lanes):
        hi = [v[2 * i] - v[2 * i + 1] for _, w, v in samples if (w >> (2 * i)) & 1]
        lo = [v[2 * i] - v[2 * i + 1] for _, w, v in samples if not (w >> (2 * i)) & 1]
        vh, vl = (min(hi) if hi else 0.0), (max(lo) if lo else 0.0)
        ok = vh > 0.2 and vl < -0.2
        ok_all &= ok
        res.add(f"TMDS {lane} toggles (GPIO{p}/{n})", ok,
                f"pad Vdiff +{vh:.3f} / {vl:.3f} V")
    sink = _find(pico, r"hdmi")
    res.add("HDMI sink model", None, f"{type(sink[0]).__name__} found" if sink else
            "no HDMI sink model: pad levels only")
    return ok_all


def poll_gamepads(pico: Pico, cfg: dict, res: Results, settle_ms: float = 2.0):
    if not pico.usb_host_init():
        res.add("USB host init", False, "XOSC not running: USB PHY has no 48 MHz clock")
        return []
    yield from pico.sleep_ms(settle_ms)
    speed, devs = pico.usb_host_enumerate()
    ls = pico.usb_line_state()
    if speed is None:
        hub = _find(pico, r"fe1|hub")
        res.add("USB device attached", False, f"line state {ls}: no device pull-up seen"
                + ("" if hub else " (no FE1.1s hub model in circuit)"))
        return []
    res.add("USB device attached", True, f"{speed} speed (line state {ls})")
    pads = [d for d in devs if "hid" in str(_attr(d, "kind", "")).lower()
            or "gamepad" in str(_attr(d, "name", "")).lower()] or list(devs)
    res.add("USB enumeration", bool(devs), f"{len(devs)} device(s): "
            + ", ".join(str(_attr(d, "name", d)) for d in devs))
    for k, dev in enumerate(pads[:2]):
        rep = None
        for meth in ("poll", "read_report", "hid_report"):
            fn = getattr(dev, meth, None) or (dev.get(meth) if isinstance(dev, dict) else None)
            if callable(fn):
                rep = fn()
                break
        res.add(f"gamepad P{k + 1} report", rep is not None, f"{rep!r}")
    if len(pads) < 2:
        res.add("two gamepads", False, f"{len(pads)} found")
    return pads


def _attr(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main(pico: Pico, cfg: dict | None = None, results: Results | list | None = None,
         rom_lba: int = 0, steps=("usb_sel", "sd", "psram", "tmds", "usb")):
    """Demo firmware entry point (a generator; see ``sim.firmware.api.attach``).

    ``results`` collects the rows (a :class:`Results`, or a plain list that
    gets the same dicts). ``steps`` selects which steps to run.
    """
    cfg = cfg or PIN_CONFIG
    res = results if isinstance(results, Results) else Results()
    res.add("boot", True, f"firmware '{cfg['name']}' started at {pico.time_us():.1f} us")
    table = {"usb_sel": lambda: usb_mux_select(pico, cfg, res),
             "sd": lambda: sd_read_header(pico, cfg, res, rom_lba),
             "psram": lambda: psram_test(pico, cfg, res),
             "tmds": lambda: tmds_toggle(pico, cfg, res),
             "usb": lambda: poll_gamepads(pico, cfg, res)}
    for name in steps:
        try:
            yield from table[name]()
        except Exception as exc:            # a failed step must not stop the others
            res.add(f"{name} step", False, f"{type(exc).__name__}: {exc}")
        if results is not None and results is not res:
            results[:] = list(res)
    pico.log("demo done")
    return res


def format_results(rows) -> str:
    return "\n".join(f"  {r['status']:4s}  {r['step']:32s} {r['detail']}" for r in rows)


__all__ = ["PIN_CONFIG", "Results", "main", "format_results", "usb_mux_select",
           "sd_read_header", "psram_test", "tmds_toggle", "poll_gamepads"]
