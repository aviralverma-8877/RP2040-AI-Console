"""Scenario: initialise the microSD card and read the ROM header over GPIO2-5.

The card (:class:`sim.chips.sdcard.SdCard`, loaded with the FAT16 test image
from :mod:`sim.data.make_sd_image`) sits in socket J3. The host is a
stand-in SPI master (:class:`SpiHost`) on U1's GPIO2-5 pads, so the traffic
runs bit by bit over the schematic nets, the J3 contacts and the board
pull-ups (R17-R21). It plays the usual SD-over-SPI driver sequence:

    >= 1 ms after power, 80 clocks with CS high, CMD0, CMD8, CMD55+ACMD41
    until ready, CMD58 (CCS), CMD16(512), then CMD17 reads walking the
    MBR -> FAT16 boot sector -> root dir -> /NES -> TEST.NES first block.

Only the nets the SD path touches are built (:func:`board_slice`) so the
transient stays fast; ``copper=True`` keeps the PCB trace resistance of
those nets. Run::

    py -3.12 -m sim.scenarios.sd_read            # full FAT walk
    py -3.12 -m sim.scenarios.sd_read --no-pullup-miso   # fault: remove R19

:class:`SpiHost` and :func:`board_slice` are also used by the PSRAM scenario.
The full RP2040 model (``sim.chips.rp2040``) needs the supplies and the
flash boot to reach its firmware; the stand-in keeps these scenarios
independent of that.
"""

from __future__ import annotations

import argparse
import struct
import sys
from dataclasses import dataclass, field

from sim import BOARD_JSON
from sim.board_sim import BoardSim
from sim.chips.sdcard import (DATA_ACCEPTED, R1_IDLE, TOKEN_START, SdCard, command_frame, crc16,
                              pullup_check)
from sim.data.make_sd_image import build_image, cluster_lba, fat16_find, fat16_open, read_file
from sim.netlist import load_board
from sim.nets import NetModel, PCB_JSON, load_pcb_nets
from sim.parts import Behavioral
from sim.parts.digital import Pin, SpiMaster
from sim.parts.passive import VSource
from sim.registry import REGISTRY, load_plugins
from sim.solver import Circuit

SD_NETS = ("/SD_SCK", "/SD_MOSI", "/SD_MISO", "/SD_CS", "/SD_DAT1", "/SD_DAT2")
SD_GPIO = {"SCK": 2, "MOSI": 3, "MISO": 4, "CS": 5}          # project.md: SPI0 on GPIO2-5
U1_PAD = {2: "4", 3: "5", 4: "6", 5: "7", 18: "29", 19: "30", 20: "31", 21: "32"}  # GPIO -> pin


class HostError(RuntimeError):
    """Raised inside host firmware when the device does not answer as expected."""


# ---------------------------------------------------------------------------
# Stand-in SPI host on the RP2040 pads
# ---------------------------------------------------------------------------
class SpiHost(Behavioral):
    """Bit-level SPI master running a generator "firmware" on four pad nodes.

    The program is ``program(host)`` -> generator. It yields operations and
    gets results back; use the helper generators with ``yield from``:

    * ``rx = yield from host.xfer(data)``: full-duplex transfer (bytes in, bytes out)
    * ``yield from host.cs(level)``: drive CS, then wait half a clock
    * ``yield from host.wait(seconds)``
    * ``v = yield from host.probe(node)``: sim-only voltmeter on a node
    * ``host.set_freq(hz)``, ``host.miso.set_pull("up")`` take effect at once.

    The return value of the program lands in :attr:`result`; an exception
    is stored in :attr:`error` (and the program stops) instead of crashing
    the solver.

    Pins are RP2040 pads (``sim.parts.digital.Pin`` defaults, 4 mA) powered
    from ``vdd``. ``miso_pull`` models the RP2040 internal pull-up/down.
    """

    def __init__(self, name: str, sck: str, mosi: str, miso: str, cs: str, program,
                 freq: float = 400e3, mode: int = 0, vdd: str | float = "+3V3",
                 miso_pull: str | None = None):
        super().__init__(name, ())
        self.sck_pin = Pin(f"{name}.SCK", sck, vdd=vdd, drive=mode >> 1)
        self.mosi = Pin(f"{name}.MOSI", mosi, vdd=vdd, drive=1)
        self.miso = Pin(f"{name}.MISO", miso, vdd=vdd, pull=miso_pull)
        self.cs_pin = Pin(f"{name}.CS", cs, vdd=vdd, drive=1)
        self.spi = SpiMaster(self.sck_pin, self.mosi, self.miso, None, freq=freq, mode=mode)
        self._gen = program(self)
        self._resume = 0.0
        self._send = None
        self.t = 0.0
        self.sol = None
        self.done = False
        self.result = None
        self.error: str | None = None
        self.t_done: float | None = None
        self.bytes_moved = 0

    # ---- firmware helpers (use with ``yield from``) ---------------------------
    def xfer(self, data):
        rx = yield ("xfer", bytes(data))
        return rx

    def cs(self, level: int):
        yield ("cs", int(level))

    def wait(self, seconds: float):
        yield ("wait", float(seconds))

    def probe(self, node: str):
        v = yield ("probe", node)
        return v

    def set_freq(self, hz: float) -> None:
        self.spi.freq = float(hz)

    # ---- solver hooks ---------------------------------------------------------
    def subparts(self):
        return [self.sck_pin, self.mosi, self.miso, self.cs_pin]

    def stamp(self, ctx):
        pass

    def sample(self, t, sol):
        self.t, self.sol = t, sol
        nxt = self.spi.poll(t, sol)
        if self.spi.busy:
            return nxt
        return self._advance(t)

    def update(self, t):
        return self.spi.take_changed() | self.cs_pin.take_changed() | self.miso.take_changed()

    def _advance(self, t: float):
        eps = 1e-15 + 1e-9 * self.spi.half
        for _ in range(100000):
            if self.done:
                return None
            if t < self._resume - eps:
                return self._resume
            try:
                op = self._gen.send(self._send)
            except StopIteration as stop:
                self.done, self.result, self.t_done = True, stop.value, t
                return None
            except Exception as exc:          # report, do not crash the solver
                self.done, self.error, self.t_done = True, f"{type(exc).__name__}: {exc}", t
                if getattr(self, "circuit", None) is not None:
                    self.circuit.note(t, f"{self.name}: firmware error {self.error}")
                return None
            self._send = None
            kind = op[0]
            if kind == "xfer":
                self.bytes_moved += len(op[1])
                self.spi.start(t, op[1], done=self._xfer_done)
                return self.spi.poll(t, self.sol)
            if kind == "cs":
                self.cs_pin.drive(op[1])
                self._resume = t + self.spi.half
            elif kind == "wait":
                self._resume = t + op[1]
            elif kind == "probe":
                self._send = self.sol.v(op[1])
            else:
                raise ValueError(f"unknown host op {op!r}")
        raise RuntimeError("host program loops without consuming time")

    def _xfer_done(self, rx: bytes) -> None:
        self._send = rx


def run_until_done(ckt: Circuit, host: SpiHost, t_max: float = 1.0, chunk: float = 5e-3,
                   dt: float = 0.25e-6) -> float:
    """Run transient chunks until the host program finishes (or ``t_max``); returns t."""
    t = 0.0
    while not host.done and t < t_max:
        res = ckt.transient(t_stop=t + chunk, dt=dt, t_start=t, method="be", record=False,
                            dv_max=50.0, uic=False)
        t = float(res.t[-1])
    return t


# ---------------------------------------------------------------------------
# Board slice: only the parts on a set of nets
# ---------------------------------------------------------------------------
def board_slice(nets, exclude=("U1",), extra=(), copper: bool = True, rail_v: float = 3.3,
                drop_refs=(), rail_node: str = "+3V3", rail_source=None,
                board=None) -> BoardSim:
    """Build a small circuit from the real schematic: every component on ``nets``.

    Components are built by the registry (resistor pull-ups, the J3 socket
    contacts, chip models such as U3), so their pins land on the same pad
    nodes as in the full board. ``exclude`` refs (U1) are left out so a
    stand-in host can sit on their pads; ``drop_refs`` simulates a missing
    part (fault injection). ``rail_node`` gets an ideal ``rail_v`` source
    (or ``rail_source``: a float or waveform callable). ``board`` is an
    in-memory ``Board`` (e.g. a fault-injected copy); default: board.json.
    """
    board = board if board is not None else load_board(BOARD_JSON)
    pcb = load_pcb_nets(PCB_JSON) if copper else None
    nm = NetModel.from_board(board.nets, pcb, copper=set(nets) if copper else False)
    load_plugins(REGISTRY)
    refs = {ref for net in nets for ref, _ in board.nets.get(net, [])}
    refs = (refs | set(extra)) - set(exclude) - set(drop_refs)
    sim = BoardSim(board, nm, Circuit())
    for ref in sorted(refs):
        res = REGISTRY.build(board.components[ref], nm.node)
        if hasattr(res, "parts"):
            sim.mapped[ref] = res
            for p in res.parts:
                sim.circuit.add(p)
        else:
            sim.unmapped.append(res)
    used = {n for p in sim.circuit.parts.values() for n in p.nodes}
    for net, wire in nm.wires.items():
        if any(n in used for n in wire.nodes):
            sim.circuit.add(wire)
    src = rail_source if rail_source is not None else rail_v
    sim.circuit.add(VSource("RAIL", rail_node, "GND", src))
    return sim


def host_on_gpios(sim: BoardSim, program, gpio: dict[str, int], name: str = "HOST",
                  **kw) -> SpiHost:
    """A :class:`SpiHost` on U1's pads for ``gpio`` = {SCK, MOSI, MISO, CS: gpio number}."""
    node = {role: sim.node("U1", U1_PAD[g]) for role, g in gpio.items()}
    host = SpiHost(name, node["SCK"], node["MOSI"], node["MISO"], node["CS"], program, **kw)
    sim.add(host)
    return host


# ---------------------------------------------------------------------------
# Host-side SD driver (what a FatFs diskio for SPI does)
# ---------------------------------------------------------------------------
@dataclass
class SdLog:
    """What the driver saw: responses per command and the blocks it read."""
    responses: list = field(default_factory=list)       # (name, bytes)
    acmd41_polls: int = 0
    sdhc: bool | None = None
    blocks: dict = field(default_factory=dict)          # lba -> bytes
    misreads: int = 0


def sd_command(host: SpiHost, log: SdLog, idx: int, arg: int = 0, extra: int = 0,
               max_ncr: int = 8):
    """Send one command (CS already low); returns (R1, extra response bytes)."""
    yield from host.xfer(command_frame(idx, arg))
    for _ in range(max_ncr + 1):
        r = (yield from host.xfer(b"\xff"))[0]
        if not r & 0x80:
            break
    else:
        raise HostError(f"CMD{idx}: no R1 within {max_ncr} bytes (MISO stuck at 0x{r:02X})")
    rest = (yield from host.xfer(b"\xff" * extra)) if extra else b""
    log.responses.append((f"CMD{idx}", bytes([r]) + rest))
    return r, rest


def sd_init(host: SpiHost, log: SdLog, f_init: float = 400e3, f_run: float = 12.5e6):
    """Power-up sequence to the transfer state; returns True for SDHC (CCS)."""
    host.set_freq(f_init)
    yield from host.wait(1.1e-3)                       # >= 1 ms after VDD (spec 6.4.1)
    yield from host.cs(1)
    yield from host.xfer(b"\xff" * 10)                 # 80 clocks, CS high
    yield from host.cs(0)
    r1, _ = yield from sd_command(host, log, 0)
    if r1 != R1_IDLE:
        raise HostError(f"CMD0: R1 0x{r1:02X}, expected 0x01")
    r1, r7 = yield from sd_command(host, log, 8, 0x1AA, extra=4)
    if r1 != R1_IDLE or r7[2:] != b"\x01\xaa":
        raise HostError(f"CMD8: R1 0x{r1:02X} R7 {r7.hex()}")
    for k in range(200):
        r1, _ = yield from sd_command(host, log, 55)
        r1, _ = yield from sd_command(host, log, 41, 1 << 30)
        log.acmd41_polls = k + 1
        if r1 == 0x00:
            break
        if r1 != R1_IDLE:
            raise HostError(f"ACMD41: R1 0x{r1:02X}")
    else:
        raise HostError("ACMD41: card stays busy")
    r1, ocr = yield from sd_command(host, log, 58, extra=4)
    if r1 or not ocr[0] & 0x80:
        raise HostError(f"CMD58: R1 0x{r1:02X} OCR {ocr.hex()}")
    log.sdhc = bool(ocr[0] & 0x40)
    r1, _ = yield from sd_command(host, log, 16, 512)
    if r1:
        raise HostError(f"CMD16: R1 0x{r1:02X}")
    host.set_freq(f_run)
    yield from host.cs(1)
    yield from host.xfer(b"\xff")
    return log.sdhc


def sd_read_block(host: SpiHost, log: SdLog, lba: int, max_nac: int = 100):
    """CMD17 one 512-byte block (CRC16 checked); returns the data."""
    yield from host.cs(0)
    arg = lba if log.sdhc else lba * 512
    r1, _ = yield from sd_command(host, log, 17, arg)
    if r1:
        raise HostError(f"CMD17 lba {lba}: R1 0x{r1:02X}")
    for _ in range(max_nac):
        tok = (yield from host.xfer(b"\xff"))[0]
        if tok != 0xFF:
            break
    if tok != TOKEN_START:
        raise HostError(f"CMD17 lba {lba}: data token 0x{tok:02X}")
    blk = yield from host.xfer(b"\xff" * 514)
    data, crc = blk[:512], int.from_bytes(blk[512:], "big")
    if crc != crc16(data):
        raise HostError(f"CMD17 lba {lba}: CRC16 0x{crc:04X} != 0x{crc16(data):04X}")
    yield from host.cs(1)
    yield from host.xfer(b"\xff")
    log.blocks[lba] = data
    return data


def sd_write_block(host: SpiHost, log: SdLog, lba: int, data: bytes, max_busy: int = 1000):
    """CMD24 one block; returns the data response token (0x05 accepted)."""
    yield from host.cs(0)
    r1, _ = yield from sd_command(host, log, 24, lba if log.sdhc else lba * 512)
    if r1:
        raise HostError(f"CMD24 lba {lba}: R1 0x{r1:02X}")
    c = crc16(data)
    yield from host.xfer(b"\xff\xfe" + bytes(data) + bytes([c >> 8, c & 0xFF]))
    resp = (yield from host.xfer(b"\xff"))[0] & 0x1F
    for _ in range(max_busy):
        if (yield from host.xfer(b"\xff"))[0] == 0xFF:
            break
    yield from host.cs(1)
    yield from host.xfer(b"\xff")
    return resp


def rom_header_program(path: str = "/NES/TEST.NES", walk: bool = True, lba_direct=None,
                       miso_pullup_check: bool = True):
    """Host firmware: init, then find ``path`` on FAT16 and return its first 16 bytes.

    ``walk=False`` skips the FAT walk and reads ``lba_direct`` (faster tests).
    """
    def program(host: SpiHost):
        log = SdLog()
        host.sd_log = log
        if miso_pullup_check:
            yield from host.wait(2e-6)
            host.miso_idle_v = yield from host.probe(host.miso.node)
        yield from sd_init(host, log)
        if not walk:
            blk = yield from sd_read_block(host, log, lba_direct)
            return blk[:16]
        cache = {}

        def read(lba):                       # synchronous view for the FAT helpers
            return cache[lba]

        def need(lbas):
            for lba in lbas:
                if lba not in cache:
                    cache[lba] = yield from sd_read_block(host, log, lba)

        yield from need([0])
        s0 = cache[0]
        lba0 = 0 if s0[0] in (0xEB, 0xE9) else struct.unpack_from("<I", s0, 454)[0]
        yield from need([lba0])
        geo = fat16_open(read)
        host.geometry = geo
        yield from need(range(geo["root"], geo["root"] + 1))
        # one root sector and one directory cluster are enough for this image
        geo_small = dict(geo, root_secs=1)
        parts = [p for p in path.split("/") if p]
        dir_hit = fat16_find(read, geo_small, "/" + parts[0])
        yield from need([cluster_lba(geo, dir_hit[0])])
        cl, size, _ = fat16_find(read, geo_small, path)
        first = cluster_lba(geo, cl)
        yield from need([first])
        host.file_size = size
        return cache[first][:16]
    return program


# ---------------------------------------------------------------------------
# Scenario
# ---------------------------------------------------------------------------
def run(walk: bool = True, copper: bool = True, sdhc: bool = True, drop_refs=(),
        miso_pull: str | None = None, image: bytes | None = None, t_max: float = 0.5,
        verbose: bool = False, board=None) -> dict:
    """Run the SD scenario; returns a result dict (``ok`` plus details)."""
    image = image if image is not None else build_image()
    sim = board_slice(SD_NETS, copper=copper, drop_refs=drop_refs, board=board)
    card = SdCard.in_socket(sim, "J3", image=image, sdhc=sdhc)
    sim.add(card)
    expected = read_file(image)[:16]
    lba_direct = None
    if not walk:
        rb = lambda lba: image[lba * 512:(lba + 1) * 512]
        geo = fat16_open(rb)
        lba_direct = cluster_lba(geo, fat16_find(rb, geo, "/NES/TEST.NES")[0])
    host = host_on_gpios(sim, rom_header_program(walk=walk, lba_direct=lba_direct), SD_GPIO,
                         miso_pull=miso_pull)
    t_end = run_until_done(sim.circuit, host, t_max=t_max)
    header = host.result
    pulls = pullup_check(sim.board, "J3",
                         host_pullup={"DAT0": 65e3} if miso_pull == "up" else None,
                         missing=drop_refs)
    out = {
        "ok": host.error is None and header == expected and not card.violations,
        "header": header, "expected": expected, "error": host.error,
        "is_ines": bool(header) and header[:4] == b"NES\x1a",
        "t_end": t_end, "t_done": host.t_done, "violations": list(card.violations),
        "commands": [(f"CMD{i}", r) for _, i, _, r in card.commands],
        "blocks_read": list(card.blocks_read), "bytes": host.bytes_moved,
        "misreads": host.spi.misreads, "miso_idle_v": getattr(host, "miso_idle_v", None),
        "pullups": pulls, "sdhc": getattr(getattr(host, "sd_log", None), "sdhc", None),
        "card": card, "host": host, "sim": sim,
        "I_card_mA": card.load.i_set * 1e3,
    }
    if verbose:
        print(report(out))
    return out


def report(out: dict) -> str:
    lines = [f"SD scenario: {'PASS' if out['ok'] else 'FAIL'}  (sim time "
             f"{(out['t_done'] or out['t_end']) * 1e3:.2f} ms, {out['bytes']} bytes moved)"]
    if out["error"]:
        lines.append(f"  host error: {out['error']}")
    h = out["header"]
    lines.append(f"  ROM header : {h.hex(' ') if h else None}  (iNES: {out['is_ines']})")
    lines.append(f"  expected   : {out['expected'].hex(' ')}")
    lines.append(f"  card       : SDHC={out['sdhc']}, blocks read {out['blocks_read']}")
    if out["miso_idle_v"] is not None:
        lines.append(f"  MISO idle (all released) = {out['miso_idle_v']:.3f} V")
    lines.append(f"  MISO misreads (between VIL/VIH): {out['misreads']}")
    for fn, r in out["pullups"].items():
        lines.append(f"  pull-up {fn:5s} {r['net']:10s} {'ok ' if r['ok'] else 'BAD'} {r['note']}")
    for t, v in out["violations"]:
        lines.append(f"  VIOLATION t={t * 1e3:.3f} ms: {v}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--direct", action="store_true", help="read the file block directly (no FAT walk)")
    ap.add_argument("--no-copper", action="store_true", help="ideal nets")
    ap.add_argument("--sdsc", action="store_true", help="byte-addressed SDSC card")
    ap.add_argument("--no-pullup-miso", action="store_true", help="fault: remove R19 (MISO pull-up)")
    ap.add_argument("--rp-pullup", action="store_true", help="enable the RP2040 MISO pull-up")
    a = ap.parse_args(argv)
    out = run(walk=not a.direct, copper=not a.no_copper, sdhc=not a.sdsc,
              drop_refs=("R19",) if a.no_pullup_miso else (),
              miso_pull="up" if a.rp_pullup else None, verbose=True)
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
