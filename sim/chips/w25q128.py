"""Winbond W25Q128JV (U2) QSPI flash, behavioral, standard-SPI commands.

Numbers from ``sim.params.W25Q128JV`` (W25Q128JV datasheet rev. I/J):
VCC 2.7-3.6 V, tVSL 20 us power-up delay, JEDEC ID EF 40 18, 16 MB.

Commands (datasheet sec 8): 0x9F JEDEC ID, 0x90 manufacturer/device ID,
0xAB release power-down / device ID, 0x4B unique ID, 0x05/0x35/0x15 status,
0x03 read, 0x0B fast read, 0x06/0x04 write enable/disable, 0x02 page program,
0x20 sector erase, 0xD8 64 KB block erase, 0xC7/0x60 chip erase, 0xB9 power
down, 0x66/0x99 reset. Program and erase take the datasheet typical time
(status BUSY bit set meanwhile). Quad modes are not modelled.

Electrical: CS, CLK, DI (IO0), DO (IO1), WP (IO2) and HOLD (IO3) are
:class:`sim.parts.digital.Pin` on VCC with CMOS thresholds (0.3/0.7 VCC,
sec 9.4). DO is driven only while selected. HOLD low pauses the bus. Supply
draw is a conductance: standby / read / program / power-down.
"""

from __future__ import annotations

from typing import Callable

from sim import params
from sim.chips.rp2040 import SupplyLoad, clean_pin_name
from sim.parts import Behavioral, Part
from sim.parts.digital import LogicLevels, Pin, SpiSlave
from sim.registry import register

P = params.W25Q128JV
SECTOR = P["sector_bytes"]
UNIQUE_ID = bytes.fromhex("D1640C3A5B2E1F07")    # arbitrary per-device value


class W25Q128(Behavioral):
    """Behavioral W25Q128JV. ``nodes`` maps pin name (CS, CLK, DI, DO, WP, HOLD, VCC) -> node."""

    def __init__(self, ref: str, nodes: dict[str, str], p: dict | None = None,
                 image: bytes | None = None):
        super().__init__(ref, ())
        self.p = p or P
        vcc = nodes["VCC"]
        self.vcc = vcc
        lv = LogicLevels(P["VIL_frac"] * 3.3, P["VIH_frac"] * 3.3, 0.0)
        mk = lambda n: Pin(f"{ref}.{n}", nodes[n], vdd=vcc, levels=lv)  # noqa: E731
        self.cs, self.clk, self.di, self.do = mk("CS"), mk("CLK"), mk("DI"), mk("DO")
        self.wp = mk("WP") if "WP" in nodes else None
        self.hold = mk("HOLD") if "HOLD" in nodes else None
        self._pins = [x for x in (self.cs, self.clk, self.di, self.do, self.wp, self.hold) if x]
        self.load = SupplyLoad(f"{ref}.I_vcc", vcc, 3.3)
        self.spi = SpiSlave(self.clk, self.di, self.do, self.cs, mode=0,
                            on_select=self._on_select, on_byte=self._on_byte,
                            on_deselect=self._on_deselect)
        self._mem: dict[int, bytearray] = {}
        if image:
            self.load_image(image)
        self.log: list[tuple[float, str]] = []
        self.commands: list[int] = []          # opcode history
        self._reset_state()

    # ---- construction --------------------------------------------------------
    @classmethod
    def from_component(cls, comp, node: Callable[[str], str] | None = None, p=None,
                       image=None) -> "W25Q128":
        """Build from a ``sim.netlist.Component``; ``node(pin)`` defaults to the net name."""
        node = node or (lambda num: comp.pins[num].net or f"{comp.ref}.nc{num}")
        nodes = {clean_pin_name(pp.name): node(n) for n, pp in comp.pins.items()}
        nodes.pop("GND", None)
        return cls(comp.ref, nodes, p, image)

    def subparts(self) -> list[Part]:
        return [*self._pins, self.load]

    def stamp(self, ctx) -> None:   # pragma: no cover - parent of subparts is not stamped
        pass

    def init(self, sol, uic: bool) -> None:
        self._reset_state()

    def _reset_state(self) -> None:
        self.powered = False
        self.t_power = None
        self.now = 0.0
        self.wel = False
        self.busy_until = 0.0
        self.power_down = False
        self._cmd = None
        self._hdr: list[int] = []
        self._out = iter(())
        self._prog: list[int] = []
        self._pending: Callable[[], None] | None = None

    def note(self, t: float, text: str) -> None:
        self.log.append((t, text))
        ckt = getattr(self, "circuit", None)
        if ckt is not None:
            ckt.note(t, f"{self.name}: {text}")

    # ---- memory ----------------------------------------------------------------
    def load_image(self, data: bytes, addr: int = 0) -> None:
        """Copy ``data`` into the array at ``addr``."""
        for k, b in enumerate(bytes(data)):
            self._write(addr + k, b)

    def read(self, addr: int, n: int = 1) -> bytes:
        """Backdoor read of ``n`` bytes (wraps at 16 MB as the chip does)."""
        return bytes(self._byte(addr + k) for k in range(n))

    def _byte(self, addr: int) -> int:
        addr %= P["size_bytes"]
        sec = self._mem.get(addr // SECTOR)
        return 0xFF if sec is None else sec[addr % SECTOR]

    def _write(self, addr: int, value: int) -> None:
        addr %= P["size_bytes"]
        sec = self._mem.setdefault(addr // SECTOR, bytearray(b"\xff" * SECTOR))
        sec[addr % SECTOR] = value & 0xFF

    def _erase(self, addr: int, size: int) -> None:
        base = (addr // size) * size
        for s in range(base // SECTOR, (base + size) // SECTOR):
            self._mem.pop(s, None)

    @property
    def busy(self) -> bool:
        return self.now < self.busy_until

    @property
    def status1(self) -> int:
        return (1 if self.busy else 0) | (2 if self.wel else 0)

    # ---- SPI command state machine -------------------------------------------------
    def _on_select(self):
        self._cmd, self._hdr, self._prog, self._pending = None, [], [], None
        self._out = iter(())
        return None

    def _stream(self, gen):
        self._out = iter(gen)
        return next(self._out, None)

    def _data_from(self, addr: int):
        while True:
            yield self._byte(addr)
            addr += 1

    def _on_byte(self, rx: int):
        if self._cmd is None:
            self._cmd = rx
            self.commands.append(rx)
            return self._begin(rx)
        need = {0x03: 3, 0x0B: 4, 0x90: 3, 0xAB: 3, 0x4B: 4, 0x02: 3, 0x20: 3,
                0xD8: 3}.get(self._cmd, 0)
        if len(self._hdr) < need:
            self._hdr.append(rx)
            if len(self._hdr) == need:
                return self._header_done()
            return None
        if self._cmd == 0x02:
            self._prog.append(rx)
            return None
        return next(self._out, None)

    def _addr(self) -> int:
        h = self._hdr
        return (h[0] << 16) | (h[1] << 8) | h[2]

    def _begin(self, cmd: int):
        if self.power_down and cmd != 0xAB:
            return None
        if self.busy and cmd not in (0x05, 0x35, 0x15):
            self.note(self.now, f"command 0x{cmd:02X} ignored while BUSY")
            self._cmd = -1
            return None
        if cmd == 0x9F:
            return self._stream(P["jedec_id"])
        if cmd == 0x05:
            return self._stream(iter(lambda: self.status1, None))
        if cmd in (0x35, 0x15):
            return self._stream(iter(lambda: 0x00, None))
        if cmd == 0x06:
            self._pending = lambda: setattr(self, "wel", True)
        elif cmd == 0x04:
            self._pending = lambda: setattr(self, "wel", False)
        elif cmd in (0xC7, 0x60):
            self._pending = lambda: self._program_op("chip erase", lambda: self._mem.clear(),
                                                     P["t_sector_erase"] * 10)
        elif cmd == 0xB9:
            self._pending = lambda: setattr(self, "power_down", True)
        elif cmd == 0x99:
            self._pending = lambda: (self._reset_soft(), self.note(self.now, "software reset"))
        elif cmd not in (0x03, 0x0B, 0x90, 0xAB, 0x4B, 0x02, 0x20, 0xD8, 0x66):
            self.note(self.now, f"unsupported command 0x{cmd:02X}")
        return None

    def _header_done(self):
        cmd, a = self._cmd, self._addr()
        if cmd in (0x03, 0x0B):
            return self._stream(self._data_from(a))
        if cmd == 0x90:
            return self._stream(iter([0xEF, 0x17] * 4096) if a & 1 == 0 else
                                iter([0x17, 0xEF] * 4096))
        if cmd == 0xAB:
            self.power_down = False
            return self._stream(iter(lambda: 0x17, None))
        if cmd == 0x4B:
            return self._stream(UNIQUE_ID)
        if cmd == 0x20:
            self._pending = lambda: self._program_op("sector erase",
                                                     lambda: self._erase(a, SECTOR),
                                                     P["t_sector_erase"])
        elif cmd == 0xD8:
            self._pending = lambda: self._program_op("block erase",
                                                     lambda: self._erase(a, 65536),
                                                     P["t_sector_erase"] * 3)
        elif cmd == 0x02:
            self._pending = lambda: self._program_op("page program",
                                                     lambda: self._page_program(a),
                                                     P["t_page_program"])
        return None

    def _page_program(self, addr: int) -> None:
        page, off = addr & ~0xFF, addr & 0xFF
        for k, b in enumerate(self._prog[-256:]):
            ad = page | ((off + k) & 0xFF)          # wraps inside the page (sec 8.2.14)
            self._write(ad, self._byte(ad) & b)     # programming only clears bits

    def _program_op(self, what: str, fn: Callable[[], None], t_op: float) -> None:
        if not self.wel:
            self.note(self.now, f"{what} ignored: write enable not set")
            return
        fn()
        self.wel = False
        self.busy_until = self.now + t_op

    def _reset_soft(self) -> None:
        self.wel, self.power_down, self.busy_until = False, False, 0.0

    def _on_deselect(self):
        if self._pending is not None:
            self._pending()
        self._pending, self._cmd = None, None

    # ---- solver hooks ---------------------------------------------------------------
    def sample(self, t: float, sol) -> float | None:
        self.now = t
        v = sol.v(self.vcc)
        if v < P["VCC_range"][0]:
            if self.powered:
                self.note(t, f"VCC {v:.2f} V below {P['VCC_range'][0]} V: off")
            self._reset_state()
            self.now = t
            self.do.release()
            self._set_load()
            return None
        if not self.powered:
            self.powered, self.t_power = True, t
        ready_at = self.t_power + P["tVSL"]
        cs_low = self.cs.read(sol) == 0
        if t < ready_at:
            if cs_low:
                self.note(t, "CS low before tVSL: command ignored")
            self._set_load()
            return ready_at
        if self.hold is not None and cs_low and self.hold.read(sol) == 0:
            self.do.release()
            self._set_load()
            return None
        self.spi.poll(sol)
        self._set_load()
        return self.busy_until if self.busy_until > t else None

    def _set_load(self) -> None:
        if not self.powered:
            i = 0.0
        elif self.busy:
            i = P["I_program_mA"] * 1e-3
        elif self.spi.selected:
            i = P["I_read_mA"] * 1e-3
        elif self.power_down:
            i = P["I_power_down"]
        else:
            i = P["I_standby"]
        self.load.set_current(i)

    def update(self, t: float) -> bool:
        changed = False
        for pin in self._pins:
            changed |= pin.take_changed()
        if self.load.changed:
            self.load.changed, changed = False, True
        return changed


@register(name="w25q128", mpn="W25Q128", priority=10)
def make_w25q128(b):
    """Registry factory: U2 on its pad nodes."""
    return W25Q128.from_component(b.comp, node=b.node, p=b.params)


__all__ = ["W25Q128", "make_w25q128"]
