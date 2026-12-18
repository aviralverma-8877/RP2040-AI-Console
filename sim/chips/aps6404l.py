"""APS6404L-3SQR 64 Mbit (8 MB) PSRAM, U3, as a bit-level SPI behavioral model.

On this board U3 hangs off GPIO18-21 (CS, SCK, SI/SIO0, SO/SIO1) with SIO2
and SIO3 pulled up by R15/R16 (10 k), so only the 1-bit SPI command set can
work. The model answers on the real nets through :class:`sim.parts.digital.Pin`
and a :class:`TriSlave` (an ``SpiSlave`` that can leave SO high-Z).

Commands (APS6404L datasheet, "Command/Address/Data" table, SPI mode):

====== ============================== =========================================
 code   name                           frame after the opcode
====== ============================== =========================================
 0x03   Read                           A[23:0], then data (f <= 33 MHz)
 0x0B   Fast Read                      A[23:0], 8 wait cycles, then data
 0x02   Write                          A[23:0], then data in
 0x9F   Read ID                        A[23:0] (don't care), MF ID 0x0D, KGD 0x5D, EID
 0x66   Reset Enable                   none
 0x99   Reset                          none, must directly follow 0x66
 0x35   Enter QPI                      none; flagged here: SIO2/3 are not wired
====== ============================== =========================================

Checks recorded in :attr:`Aps6404l.violations` (and in the circuit event log):

* CE# low longer than tCEM (8 us): the part self-refreshes only while CE# is
  high, so a longer burst may lose data.
* a command less than t_powerup (150 us) after VDD reached VDD_min.
* SCK faster than the command allows (33 MHz for 0x03, 133 MHz otherwise).
* SIO2 or SIO3 not a clean logic 1 at CE# fall (they must be pulled up for
  SPI mode; floating they can be read as HOLD-like garbage in QPI parts).
* unknown or QPI-only opcodes.

Helpers shared with other memory models: :class:`TriSlave` and
:class:`SupplyLoad`.
"""

from __future__ import annotations

from sim import params
from sim.parts import Behavioral, Part
from sim.parts.digital import LogicLevels, Pin, SpiSlave
from sim.registry import register

P = params.APS6404L
CMD = P["commands"]
V_NOM = 3.3                     # V, +3V3 rail the thresholds are computed at
#: Output resistance: VOH >= 0.8 VDD at 1 mA -> (0.2 * 3.3 V) / 1 mA = 660 ohm [est from DS]
R_OUT = (1.0 - P["VOH_min_frac"]) * V_NOM / 1e-3
#: Extended ID bytes after MF ID / KGD. The real part returns a 48-bit EID
#: (density code in the top bits); the value here is a placeholder [est].
EID = (0x40, 0x00, 0x00, 0x00, 0x00, 0x00)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
class TriSlave(SpiSlave):
    """``SpiSlave`` whose next byte may be ``None``: keep MISO high-Z for it.

    Memory chips only drive their data-out pin while they have data to send;
    leaving it released lets the simulator show whether a pull-up holds the
    net at a valid level the rest of the time.
    """

    hiz = True

    def _load(self, byte):
        self.hiz = byte is None
        super()._load(byte)

    def _shift_out(self):
        if self.hiz:
            if self.miso is not None:
                self.miso.release()
            self._tx_bit += 1
            return
        super()._shift_out()


class SupplyLoad(Part):
    """A chip's supply current: conductance from VDD to VSS sized so I = i_set at v_nom.

    Being a conductance, the load falls to zero with the rail, so an
    unpowered chip draws nothing. Change it with :meth:`set` from the chip's
    ``update`` and return True so the solver re-stamps.
    """

    def __init__(self, name: str, vdd: str, vss: str = "0", i: float = 0.0, v_nom: float = V_NOM):
        super().__init__(name, (vdd, vss))
        self.i_set, self.v_nom = float(i), float(v_nom)

    def set(self, i: float) -> bool:
        """New current at nominal voltage; True if it changed."""
        i = max(float(i), 0.0)
        changed = abs(i - self.i_set) > 1e-12
        self.i_set = i
        return changed

    @property
    def g(self) -> float:
        return self.i_set / self.v_nom

    def stamp(self, ctx) -> None:
        ctx.add_conductance(self.nodes[0], self.nodes[1], self.g)

    def currents(self, sol):
        i = sol.vd(self.nodes[0], self.nodes[1]) * self.g
        return [i, -i]


class Violations(list):
    """List of ``(t, text)`` that also writes each entry to the circuit log."""

    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def add(self, t: float, text: str) -> None:
        self.append((t, text))
        ckt = getattr(self.owner, "circuit", None)
        if ckt is not None:
            ckt.note(t, f"{self.owner.name}: {text}")

    def texts(self) -> list[str]:
        return [x for _, x in self]


# ---------------------------------------------------------------------------
# The PSRAM
# ---------------------------------------------------------------------------
class Aps6404l(Behavioral):
    """APS6404L PSRAM in SPI mode (mode 0), byte-addressed, 8 MB.

    Args:
        ref: part name (``"U3"``).
        ce, so, sio2, si, sclk, sio3: pad nodes of pins 1, 2, 3, 5, 6, 7.
        vdd, vss: supply pad nodes (pins 8 and 4).
        size: memory size in bytes (default 8 MB from params).

    Attributes:
        mem: the array contents (``bytearray``).
        violations: :class:`Violations` (timing / wiring problems seen).
        log: ``[(t_select, opcode, address, nbytes)]`` one entry per CE# cycle.
        sio_state: ``{"SIO2": (V, ok), "SIO3": (V, ok)}`` at the last CE# fall.
        sio_bad: ``{"SIO2": n}`` CE# falls where the pin was not a valid high
            (only the first one is written to ``violations``).
    """

    def __init__(self, ref: str, ce: str, so: str, sio2: str, si: str, sclk: str, sio3: str,
                 vdd: str, vss: str = "0", size: int | None = None):
        super().__init__(ref, ())
        lv = LogicLevels(P["VIL_frac"] * V_NOM, P["VIH_frac"] * V_NOM, 0.0)
        mk = lambda tag, node: Pin(f"{ref}.{tag}", node, vdd=vdd, gnd=vss, levels=lv,
                                   r_high=R_OUT, r_low=R_OUT)
        self.ce, self.so, self.si = mk("CE#", ce), mk("SO", so), mk("SI", si)
        self.sclk, self.sio2, self.sio3 = mk("SCLK", sclk), mk("SIO2", sio2), mk("SIO3", sio3)
        self.vdd, self.vss = vdd, vss
        self.load = SupplyLoad(f"{ref}.IDD", vdd, vss, P["I_standby"])
        self.spi = TriSlave(self.sclk, self.si, self.so, self.ce, mode=0,
                            on_select=self._on_select, on_byte=self._on_byte,
                            on_deselect=self._on_deselect)
        self.size = int(size or P["size_bytes"])
        self.mem = bytearray(self.size)
        self.violations = Violations(self)
        self.log: list[tuple[float, int | None, int | None, int]] = []
        self.sio_state: dict[str, tuple[float, bool]] = {}
        self.sio_bad: dict[str, int] = {}          # CE# falls with SIO2/3 not high
        self.powered = False
        self.t_power_ok: float | None = None
        self.resets = 0
        self._t = 0.0
        self._reset_armed = False
        self._new_frame()

    # ---- solver hooks --------------------------------------------------------
    def subparts(self):
        return [self.ce, self.so, self.si, self.sclk, self.sio2, self.sio3, self.load]

    def stamp(self, ctx):
        pass

    def sample(self, t, sol):
        self._t = t
        vdd = sol.vd(self.vdd, self.vss)
        powered = vdd >= P["VDD_range"][0]
        if powered and not self.powered:
            self.t_power_ok = t
        if not powered and self.powered:
            self.mem[:] = bytes(self.size)          # PSRAM loses data without power
            self.so.release()
            self._new_frame()
        self.powered = powered
        if not powered:
            return None
        was_selected = self.spi.selected
        if not was_selected:
            self.sio2.read(sol)
            self.sio3.read(sol)
        self.spi.poll(sol)
        t_last, self._t_last = getattr(self, "_t_last", t), t
        if self.spi.selected:
            sck = self.sclk.value
            if sck == 1 and self._sck_prev == 0:
                te = t_last           # the host changed SCK at the previous accepted point
                if self._t_rise is not None and te > self._t_rise:
                    self._f_seen = max(self._f_seen, 1.0 / (te - self._t_rise))
                self._t_rise = te
            self._sck_prev = sck
        elif was_selected:
            self._sck_prev = 0
        return None

    def update(self, t):
        active = self.spi.selected and self.powered
        f = self._f_seen or 1e6
        i = P["I_standby"] + (P["I_active_mA"] * 1e-3 * min(1.0, f / P["f_max"]) if active else 0)
        changed = self.load.set(i)
        return self.spi.take_changed() | changed

    # ---- frame decoding ------------------------------------------------------
    def _new_frame(self) -> None:
        self.cmd: int | None = None
        self.addr = 0
        self._start: int | None = None
        self._n = 0
        self._t_rise = None
        self._sck_prev = 0
        self._f_seen = 0.0

    def _on_select(self):
        t = self._t
        self._new_frame()
        self._t_ce = t
        if self.t_power_ok is None or t - self.t_power_ok < P["t_powerup"] - 1e-12:
            since = 0.0 if self.t_power_ok is None else t - self.t_power_ok
            self.violations.add(t, f"command {since * 1e6:.1f} us after power-up "
                                   f"(tPU {P['t_powerup'] * 1e6:.0f} us)")
        for tag, pin in (("SIO2", self.sio2), ("SIO3", self.sio3)):
            ok = pin.value == 1 and not pin.indeterminate
            self.sio_state[tag] = (pin.voltage, ok)
            if not ok:
                self.sio_bad[tag] = self.sio_bad.get(tag, 0) + 1
                if self.sio_bad[tag] == 1:          # report once per pin, count the rest
                    self.violations.add(t, f"{tag} at {pin.voltage:.2f} V at CE# fall: "
                                           f"must be pulled up (SPI mode, no QPI wiring)")
        return None

    def _next(self) -> int:
        """Read the byte at the burst address and advance (wraps in a 1 KB page)."""
        a = self.addr
        page = P["page_bytes"]
        self.addr = (a & ~(page - 1)) | ((a + 1) & (page - 1))
        return self.mem[a % self.size]

    def _on_byte(self, rx: int):
        n = self._n
        self._n += 1
        if n == 0:
            return self._opcode(rx)
        c = self.cmd
        if c in (CMD["read"], CMD["fast_read"], CMD["write"], CMD["read_id"]):
            if n <= 3:
                self.addr = ((self.addr << 8) | rx) & 0xFFFFFF
                if n < 3:
                    return None
                if self.addr >= self.size and c != CMD["read_id"]:
                    self.violations.add(self._t, f"address 0x{self.addr:06X} beyond "
                                                 f"{self.size // 2**20} MB, wraps")
                    self.addr %= self.size
                self._start = self.addr
                if c == CMD["read"]:
                    return self._next()
                if c == CMD["read_id"]:
                    return P["read_id"][0]
                return None                       # write data or fast-read wait byte
            if c == CMD["fast_read"]:
                return self._next()               # n == 4 is the wait byte, data after
            if c == CMD["read"]:
                return self._next()
            if c == CMD["write"]:
                a = self.addr
                self._next()
                self.mem[a % self.size] = rx
                return None
            ident = P["read_id"] + EID
            k = n - 3
            return ident[k] if k < len(ident) else 0x00
        return None

    def _opcode(self, op: int):
        self.cmd = op
        armed, self._reset_armed = self._reset_armed, False
        if op == CMD["reset_enable"]:
            self._reset_armed = True
        elif op == CMD["reset"]:
            if armed:
                self.resets += 1
            else:
                self.violations.add(self._t, "0x99 Reset without 0x66 Reset Enable: ignored")
        elif op == CMD["enter_qpi"]:
            self.violations.add(self._t, "0x35 Enter QPI: SIO2/SIO3 are pull-ups only, "
                                         "QPI cannot work on this board")
        elif op not in (CMD["read"], CMD["fast_read"], CMD["write"], CMD["read_id"]):
            self.violations.add(self._t, f"unsupported opcode 0x{op:02X}")
        return None

    def _on_deselect(self):
        t = self._t
        low = t - self._t_ce
        if low > P["tCEM_max"] + 1e-12:
            self.violations.add(t, f"CE# low {low * 1e6:.2f} us > tCEM {P['tCEM_max'] * 1e6:.0f} us "
                                   f"(opcode 0x{(self.cmd or 0):02X}): refresh missed")
        if self.cmd is not None and self._f_seen:
            lim = P["f_read_03h_max"] if self.cmd == CMD["read"] else P["f_max"]
            if self._f_seen > lim * 1.001:
                self.violations.add(t, f"SCK {self._f_seen / 1e6:.1f} MHz > {lim / 1e6:.0f} MHz "
                                       f"for opcode 0x{self.cmd:02X}")
        self.log.append((self._t_ce, self.cmd, self._start, self._n))
        if self.cmd in (CMD["read"], CMD["fast_read"], CMD["write"], CMD["read_id"]) and self._n < 4:
            self.violations.add(t, f"opcode 0x{self.cmd:02X} cut short after {self._n} bytes")

    # ---- convenience ---------------------------------------------------------
    def report_text(self) -> str:
        lines = [f"{self.name} APS6404L: {len(self.log)} CE# cycles, resets {self.resets}"]
        for tag, (v, ok) in self.sio_state.items():
            lines.append(f"  {tag} = {v:.3f} V {'ok (pulled up)' if ok else 'NOT a valid high'}")
        for t, txt in self.violations:
            lines.append(f"  VIOLATION t={t * 1e6:.2f} us: {txt}")
        return "\n".join(lines)


@register(name="aps6404l", mpn="APS6404L", priority=10)
def make(b):
    """Registry factory for U3 (SOIC-8: 1 CE#, 2 SO, 3 SIO2, 4 VSS, 5 SI, 6 SCLK, 7 SIO3, 8 VDD)."""
    return Aps6404l(b.ref, ce=b.node("1"), so=b.node("2"), sio2=b.node("3"), si=b.node("5"),
                    sclk=b.node("6"), sio3=b.node("7"), vdd=b.node("8"), vss=b.node("4"))


__all__ = ["Aps6404l", "TriSlave", "SupplyLoad", "Violations", "make"]
