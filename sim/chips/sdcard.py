"""microSD card in SPI mode, as a bit-level behavioral model for socket J3.

The card is not a board component: it plugs into J3. :meth:`SdCard.in_socket`
attaches it to the external (card side) nodes of the J3 ``ConnectorPin``
parts, so every signal passes through the socket contact resistance and
the board nets (GPIO2 SCK -> CLK, GPIO3 MOSI -> CMD, GPIO4 MISO <- DAT0,
GPIO5 CS -> DAT3/CD).

SPI-mode state machine (SD Physical Layer Simplified Spec v9, ch. 7):

* power-up: VDD >= 2.7 V, then >= 1 ms and >= 74 clocks before CMD0 (sec 6.4.1).
* CMD0 with CS low and a valid CRC (0x95) enters SPI mode, R1 = 0x01.
* CMD8 (arg 0x1AA) -> R7 echoes the voltage and check pattern. CRC is always
  checked on CMD0 and CMD8 (sec 7.2.2); other commands only after CMD59 on.
* CMD55 + ACMD41 (HCS bit 30): R1 0x01 while initialising, 0x00 when ready.
  An SDHC card stays busy if the host never sent CMD8 or HCS = 0.
* CMD58 -> R3 with the OCR (bit 31 power-up done, bit 30 CCS).
* CMD16 set block length (SDSC only; SDHC is fixed at 512).
* CMD17 read block -> R1, Nac, token 0xFE, 512 bytes, CRC16 (or the
  out-of-range data error token 0x08).
* CMD24 write block -> R1, host sends 0xFE + 512 bytes + CRC16, card answers
  0x05 accepted / 0x0B CRC error / 0x0D write error, then holds DO low (busy).
* CMD13 -> R2, CMD59 CRC on/off; anything else is an illegal command (R1 bit 2).

DO (DAT0) is high-Z whenever the card has nothing to send, so the host only
reads 0xFF between responses if the net is pulled up. Wiring/timing problems
are collected in :attr:`SdCard.violations`. :func:`pullup_check` is the static
check of the board's pull-ups on the card lines.
"""

from __future__ import annotations

from collections import deque

from sim import params
from sim.chips.aps6404l import SupplyLoad, TriSlave, Violations
from sim.parts import Behavioral
from sim.parts.digital import LogicLevels, Pin
from sim.parts.passive import Capacitor

P = params.SDCARD
V_NOM = 3.3
BLOCK = P["block_bytes"]
# Output stage: VOH >= 0.75 VDD at IOH = -2 mA, VOL <= 0.125 VDD at IOL = 2 mA
# (SD Phys. spec sec 6.6.1, table "Threshold level for high voltage range") [DS]
R_OUT_HIGH = (1.0 - P["VOH_min_frac"]) * V_NOM / 2e-3     # 412 ohm
R_OUT_LOW = P["VOL_max_frac"] * V_NOM / 2e-3              # 206 ohm
# Card-internal DAT3/CD pull-up, 10-90 kohm (SD Phys. spec sec 6.6.? "RDAT3"), mid value [est]
R_DAT3_PULLUP = 50e3
# Host-side pull-ups the spec asks for on CMD and DAT0-3: RCMD/RDAT 10-100 kohm
# (SD Phys. spec sec 6.6.? "Bus signal line load") [verify]
R_PULLUP_RANGE = (10e3, 100e3)
# Card supply current while reading / writing (card dependent; spec only caps
# it at 100 mA for default speed). Typical microSD numbers [est].
I_READ = 30e-3
I_WRITE = 50e-3
OCR_VDD_WINDOW = 0x00FF8000      # 2.7-3.6 V (OCR bits 15-23) [DS]
CMD0_CRC = 0x95                  # CRC7 byte of CMD0 arg 0 [DS]

# R1 flags (sec 7.3.2.1)
R1_IDLE, R1_ILLEGAL, R1_CRC, R1_ADDRESS, R1_PARAM = 0x01, 0x04, 0x08, 0x20, 0x40
TOKEN_START = 0xFE
TOKEN_ERR_RANGE = 0x08           # data error token, out of range
DATA_ACCEPTED, DATA_CRC_ERR, DATA_WRITE_ERR = 0x05, 0x0B, 0x0D

#: microSD pin number -> function (SD Phys. spec, microSD pin assignment)
MICROSD_PINS = {"1": "DAT2", "2": "DAT3", "3": "CMD", "4": "VDD", "5": "CLK",
                "6": "VSS", "7": "DAT0", "8": "DAT1"}


# ---------------------------------------------------------------------------
# CRCs (sec 4.5)
# ---------------------------------------------------------------------------
def crc7(data: bytes) -> int:
    """CRC7 (x^7 + x^3 + 1) of ``data``, 7-bit result."""
    crc = 0
    for byte in data:
        for k in range(8):
            bit = ((byte >> (7 - k)) & 1) ^ ((crc >> 6) & 1)
            crc = ((crc << 1) & 0x7F) ^ (0x09 if bit else 0)
    return crc


def crc16(data: bytes) -> int:
    """CRC16-CCITT (x^16 + x^12 + x^5 + 1, init 0) of ``data``."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


def command_frame(index: int, arg: int = 0, crc: int | None = None) -> bytes:
    """6-byte SPI command frame; ``crc`` None computes the right CRC7 byte."""
    body = bytes([0x40 | (index & 0x3F)]) + int(arg & 0xFFFFFFFF).to_bytes(4, "big")
    last = ((crc7(body) << 1) | 1) if crc is None else crc
    return body + bytes([last & 0xFF])


# ---------------------------------------------------------------------------
# The card
# ---------------------------------------------------------------------------
class SdCard(Behavioral):
    """A microSD card answering SPI-mode commands on four signal nodes.

    Args:
        name: part name (``"SD"``).
        clk, cmd, dat0, dat3: card pin nodes (SCK, DI, DO, CS).
        vdd, vss: card supply nodes.
        image: card contents (bytes-like, multiple of 512); kept as a bytearray.
        sdhc: SDHC (block addressed, CCS = 1) or SDSC (byte addressed).
        acmd41_busy: ACMD41 calls answered "busy" before the card is ready.
        ncr / nac / busy_bytes: filler bytes before R1, before the data token,
            and DO-low bytes after a write.
        c_bypass: optional card bypass capacitance (F) across VDD/VSS.
        dat1, dat2: optional nodes; only watched (input pins, no drive).
    """

    def __init__(self, name: str, clk: str, cmd: str, dat0: str, dat3: str, vdd: str,
                 vss: str = "0", image: bytes | bytearray = b"", sdhc: bool = True,
                 acmd41_busy: int = 2, ncr: int = 1, nac: int = 2, busy_bytes: int = 4,
                 c_bypass: float | None = None, dat1: str | None = None,
                 dat2: str | None = None):
        super().__init__(name, ())
        lv = LogicLevels(P["VIL_frac"] * V_NOM, P["VIH_frac"] * V_NOM, 0.0)
        mk = lambda tag, node, **kw: Pin(f"{name}.{tag}", node, vdd=vdd, gnd=vss, levels=lv,
                                         r_high=R_OUT_HIGH, r_low=R_OUT_LOW, **kw)
        self.clk, self.cmd_pin, self.dat0 = mk("CLK", clk), mk("CMD", cmd), mk("DAT0", dat0)
        self.dat3 = mk("DAT3", dat3, pull="up", r_pull=R_DAT3_PULLUP)
        self.extra = [mk(t, n) for t, n in (("DAT1", dat1), ("DAT2", dat2)) if n]
        self.vdd, self.vss = vdd, vss
        self.load = SupplyLoad(f"{name}.IDD", vdd, vss, 0.0)
        self.cap = Capacitor(f"{name}.CBYP", vdd, vss, c_bypass) if c_bypass else None
        self.spi = TriSlave(self.clk, self.cmd_pin, self.dat0, self.dat3, mode=0,
                            on_select=lambda: None, on_byte=self._on_byte,
                            on_deselect=self._on_deselect)
        if len(image) % BLOCK:
            raise ValueError("card image size must be a multiple of 512")
        self.image = bytearray(image)
        self.sdhc, self.acmd41_busy = bool(sdhc), int(acmd41_busy)
        self.ncr, self.nac, self.busy_bytes = int(ncr), int(nac), int(busy_bytes)
        self.violations = Violations(self)
        self.commands: list[tuple[float, int, int, int | None]] = []   # (t, idx, arg, R1)
        self.blocks_read: list[int] = []
        self.blocks_written: list[int] = []
        self.powered = False
        self.t_power_ok: float | None = None
        self.f_max_seen = 0.0
        self._t = 0.0
        self._power_on_reset()

    @classmethod
    def in_socket(cls, sim, ref: str = "J3", **kw) -> "SdCard":
        """Card plugged into connector ``ref`` of a ``BoardSim``-like object.

        Uses the external nodes the registry gave the socket pins
        (``sim.ext(ref, label)``); the caller still has to ``sim.add()`` it.
        """
        from sim.registry import connector_groups
        comp = sim.board.components[ref]
        label = {n: lab for lab, nums in connector_groups(comp).items() for n in nums}
        node = {fn: sim.ext(ref, label[num]) for num, fn in MICROSD_PINS.items() if num in label}
        return cls(kw.pop("name", "SD"), clk=node["CLK"], cmd=node["CMD"], dat0=node["DAT0"],
                   dat3=node["DAT3"], vdd=node["VDD"], vss=node.get("VSS", "0"),
                   dat1=node.get("DAT1"), dat2=node.get("DAT2"), **kw)

    @property
    def n_blocks(self) -> int:
        return len(self.image) // BLOCK

    # ---- state ----------------------------------------------------------------
    def _power_on_reset(self) -> None:
        self.spi_mode = False
        self.state = "idle"           # "idle" (initialising) or "tran" (ready)
        self.crc_on = True            # SD mode always checks CRC
        self.app_cmd = False
        self.cmd8_ok = False
        self.acmd41_count = 0
        self.block_len = BLOCK
        self.clocks_since_power = 0
        self.cmd0_seen = False
        self._frame = bytearray()
        self._out: deque = deque()
        self._rx_mode = "cmd"         # "cmd", "write_wait", "write_data"
        self._wr_addr = 0
        self._wr_buf = bytearray()
        self._sck_prev = 0
        self._t_rise = None
        self._active = 0.0

    # ---- solver hooks ---------------------------------------------------------
    def subparts(self):
        parts = [self.clk, self.cmd_pin, self.dat0, self.dat3, *self.extra, self.load]
        return parts + ([self.cap] if self.cap else [])

    def stamp(self, ctx):
        pass

    def sample(self, t, sol):
        self._t = t
        vdd = sol.vd(self.vdd, self.vss)
        powered = vdd >= P["VDD_range"][0]
        if powered and not self.powered:
            self._power_on_reset()
            self.t_power_ok = t
        if not powered and self.powered:
            self.dat0.release()
            self.spi.selected = False
        self.powered = powered
        if not powered:
            return None
        self._watch_clock(t, sol)
        self.spi.poll(sol)
        return None

    def update(self, t):
        i = 0.0
        if self.powered:
            i = P["I_idle_mA"] * 1e-3 + (self._active if self.spi.selected else 0.0)
        changed = self.load.set(i)
        return self.spi.take_changed() | changed

    def _watch_clock(self, t, sol) -> None:
        """Count clocks since power-up and check the clock rate (400 kHz until ready)."""
        sck = self.clk.read(sol)
        t_last, self._t_last = getattr(self, "_t_last", t), t
        if sck == 1 and self._sck_prev == 0:
            # The host changed SCK at the previous accepted point; that is the edge time.
            t = t_last
            self.clocks_since_power += 1
            if self._t_rise is not None and t > self._t_rise:
                f = 1.0 / (t - self._t_rise)
                self.f_max_seen = max(self.f_max_seen, f)
                lim = P["f_spi_max"] if self.state == "tran" else P["f_init_max"]
                if f > lim * 1.001 and not getattr(self, "_f_flag_" + self.state, False):
                    setattr(self, "_f_flag_" + self.state, True)
                    self.violations.add(t, f"CLK {f / 1e3:.0f} kHz > {lim / 1e3:.0f} kHz "
                                           f"while {'ready' if self.state == 'tran' else 'initialising'}")
            self._t_rise = t
        self._sck_prev = sck

    # ---- byte stream ------------------------------------------------------------
    def _on_deselect(self):
        if self._rx_mode != "cmd":
            self.violations.add(self._t, "CS raised during a block write: write aborted")
        self._frame = bytearray()
        self._out.clear()
        self._rx_mode = "cmd"
        self._active = 0.0

    def _on_byte(self, rx: int):
        if self._rx_mode == "cmd":
            if self._frame or (rx & 0xC0) == 0x40:
                self._frame.append(rx)
                if len(self._frame) == 6:
                    frame, self._frame = bytes(self._frame), bytearray()
                    self._execute(frame)
        elif self._rx_mode == "write_wait" and not self._out:
            if rx == TOKEN_START:
                self._rx_mode, self._wr_buf = "write_data", bytearray()
        elif self._rx_mode == "write_data":
            self._wr_buf.append(rx)
            if len(self._wr_buf) == BLOCK + 2:
                self._finish_write()
        return self._out.popleft() if self._out else None

    def _respond(self, *data) -> None:
        self._out = deque([None] * self.ncr + list(data))

    def _r1(self, flags: int = 0) -> int:
        return (R1_IDLE if self.state == "idle" else 0) | flags

    # ---- commands -----------------------------------------------------------------
    def _execute(self, frame: bytes) -> None:
        t = self._t
        idx, arg = frame[0] & 0x3F, int.from_bytes(frame[1:5], "big")
        crc_ok = frame[5] == ((crc7(frame[:5]) << 1) | 1)
        app, self.app_cmd = self.app_cmd, False
        if not self.spi_mode:
            # SD mode: only a CRC-valid CMD0 with CS low switches the card to SPI.
            if idx == 0 and crc_ok:
                if self.clocks_since_power < 74:
                    self.violations.add(t, f"CMD0 after {self.clocks_since_power} clocks "
                                           f"(>= 74 needed after power-up)")
                since = t - (self.t_power_ok or 0.0)
                if since < P["t_powerup_ms"] * 1e-3:
                    self.violations.add(t, f"CMD0 {since * 1e3:.2f} ms after VDD ok "
                                           f"(>= {P['t_powerup_ms']:.0f} ms)")
                self.spi_mode, self.crc_on = True, False
                self._log(idx, arg, self._r1())
                self._respond(self._r1())
            else:
                self._log(idx, arg, None)
                self.violations.add(t, f"CMD{idx} ignored: card still in SD mode "
                                       f"({'bad CRC' if not crc_ok else 'send CMD0 first'})")
            return
        if (self.crc_on or idx in (0, 8)) and not crc_ok:
            self._log(idx, arg, self._r1(R1_CRC))
            self._respond(self._r1(R1_CRC))
            return
        handler = getattr(self, f"_acmd{idx}" if app else f"_cmd{idx}", None)
        if handler is None or (self.state == "idle" and idx not in (0, 1, 8, 41, 55, 58, 59)):
            self._log(idx, arg, self._r1(R1_ILLEGAL))
            self._respond(self._r1(R1_ILLEGAL))
            return
        handler(arg)

    def _log(self, idx, arg, r1) -> None:
        self.commands.append((self._t, idx, arg, r1))

    def _reply(self, idx, arg, r1, *rest) -> None:
        self._log(idx, arg, r1)
        self._respond(r1, *rest)

    def _cmd0(self, arg):
        self._power_on_reset_keep_clock()
        self._reply(0, arg, self._r1())

    def _power_on_reset_keep_clock(self) -> None:
        clocks, tp = self.clocks_since_power, self._t_rise
        self._power_on_reset()
        self.spi_mode, self.crc_on, self.clocks_since_power, self._t_rise = True, False, clocks, tp

    def _cmd8(self, arg):
        volt_ok = ((arg >> 8) & 0xF) == 0x1
        self.cmd8_ok = volt_ok
        self._reply(8, arg, self._r1(), 0x00, 0x00, 0x01 if volt_ok else 0x00, arg & 0xFF)

    def _cmd55(self, arg):
        self.app_cmd = True
        self._reply(55, arg, self._r1())

    def _acmd41(self, arg):
        hcs = bool(arg & (1 << 30))
        can_finish = (not self.sdhc) or (self.cmd8_ok and hcs)
        self.acmd41_count += 1
        if can_finish and self.acmd41_count > self.acmd41_busy:
            self.state = "tran"
        self._reply(41, arg, self._r1())

    def _cmd58(self, arg):
        ocr = OCR_VDD_WINDOW
        if self.state == "tran":
            ocr |= 1 << 31
            ocr |= (1 << 30) if self.sdhc else 0
        self._reply(58, arg, self._r1(), *ocr.to_bytes(4, "big"))

    def _cmd59(self, arg):
        self.crc_on = bool(arg & 1)
        self._reply(59, arg, self._r1())

    def _cmd13(self, arg):
        self._reply(13, arg, self._r1(), 0x00)

    def _cmd16(self, arg):
        if self.sdhc:
            self._reply(16, arg, self._r1())         # ignored, fixed 512 B
        elif not 1 <= arg <= BLOCK:
            self._reply(16, arg, self._r1(R1_PARAM))
        else:
            self.block_len = arg
            self._reply(16, arg, self._r1())

    def _address(self, arg) -> tuple[int | None, int]:
        """Byte offset for a block command, or (None, R1 flags) on error."""
        if self.sdhc:
            return arg * BLOCK, 0
        if arg % self.block_len:
            return None, R1_ADDRESS
        return arg, 0

    def _cmd17(self, arg):
        off, err = self._address(arg)
        if off is None:
            self._reply(17, arg, self._r1(err))
            return
        n = self.block_len if not self.sdhc else BLOCK
        if off + n > len(self.image):
            self._reply(17, arg, self._r1(), *([None] * self.nac), TOKEN_ERR_RANGE)
            return
        data = bytes(self.image[off:off + n])
        c = crc16(data)
        self.blocks_read.append(off // BLOCK)
        self._active = I_READ
        self._reply(17, arg, self._r1(), *([None] * self.nac), TOKEN_START, *data,
                    c >> 8, c & 0xFF)

    def _cmd24(self, arg):
        off, err = self._address(arg)
        if off is None:
            self._reply(24, arg, self._r1(err))
            return
        self._wr_addr = off
        self._rx_mode = "write_wait"
        self._active = I_WRITE
        self._reply(24, arg, self._r1())

    def _finish_write(self) -> None:
        data, rcrc = bytes(self._wr_buf[:BLOCK]), int.from_bytes(self._wr_buf[BLOCK:], "big")
        self._rx_mode = "cmd"
        if self.crc_on and rcrc != crc16(data):
            token = DATA_CRC_ERR
        elif self._wr_addr + BLOCK > len(self.image):
            token = DATA_WRITE_ERR
        else:
            self.image[self._wr_addr:self._wr_addr + BLOCK] = data
            self.blocks_written.append(self._wr_addr // BLOCK)
            token = DATA_ACCEPTED
        # data response right after the CRC, then DO held low while "programming"
        self._out = deque([token] + [0x00] * self.busy_bytes + [0xFF])

    # ---- reporting --------------------------------------------------------------
    def report_text(self) -> str:
        lines = [f"{self.name} microSD ({'SDHC' if self.sdhc else 'SDSC'}, "
                 f"{len(self.image) // 1024} KiB): spi_mode={self.spi_mode} state={self.state}, "
                 f"{len(self.commands)} commands, read blocks {self.blocks_read[:8]}, "
                 f"max CLK {self.f_max_seen / 1e6:.3f} MHz"]
        for t, txt in self.violations:
            lines.append(f"  VIOLATION t={t * 1e3:.3f} ms: {txt}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Static pull-up check on the board
# ---------------------------------------------------------------------------
def pullup_check(board, ref: str = "J3", rail: str = "+3V3",
                 host_pullup: dict[str, float] | None = None,
                 missing=()) -> dict[str, dict]:
    """Check the host-side pull-ups the SD spec asks for on CMD and DAT0-3.

    Args:
        board: ``sim.netlist.Board``.
        ref: socket reference.
        rail: supply net the pull-ups must go to.
        host_pullup: ``{function: ohm}`` internal pull-ups the firmware
            enables (e.g. ``{"DAT0": 65e3}`` for an RP2040 ``gpio_pull_up``).

    Returns ``{function: {"net", "resistors": [(ref, ohm)], "ok", "note"}}``.
    """
    from sim.registry import parse_value
    comp = board.components[ref]
    host_pullup = host_pullup or {}
    out = {}
    for num, fn in MICROSD_PINS.items():
        if fn not in ("CMD", "DAT0", "DAT1", "DAT2", "DAT3"):
            continue
        net = comp.pins[num].net if num in comp.pins else None
        res = []
        for r_ref, _pin in board.nets.get(net, []) if net else []:
            c = board.components[r_ref]
            if not r_ref.startswith("R") or r_ref in missing:
                continue
            nets = {p.net for p in c.pins.values()}
            if rail in nets:
                res.append((r_ref, parse_value(c.value)))
        if fn in host_pullup:
            res.append(("host-internal", float(host_pullup[fn])))
        if res:
            r_eff = 1.0 / sum(1.0 / r for _, r in res)
            ok = R_PULLUP_RANGE[0] <= r_eff <= R_PULLUP_RANGE[1]
            note = f"{r_eff / 1e3:.1f} k to {rail}" + ("" if ok else " (outside 10-100 k)")
        else:
            ok, note = False, "no pull-up: line floats when the card releases it"
        if fn == "DAT3" and not res:
            note += " (card has its own ~50 k DAT3 pull-up, host should still define CS)"
        out[fn] = {"net": net, "resistors": res, "ok": ok, "note": note}
    return out


__all__ = ["SdCard", "crc7", "crc16", "command_frame", "pullup_check", "MICROSD_PINS",
           "R1_IDLE", "R1_ILLEGAL", "R1_CRC", "R1_ADDRESS", "R1_PARAM", "TOKEN_START",
           "DATA_ACCEPTED", "DATA_CRC_ERR", "DATA_WRITE_ERR"]
