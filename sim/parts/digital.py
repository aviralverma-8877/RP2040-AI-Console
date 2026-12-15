"""Digital pin bridge between behavioral chip models and the MNA solver.

A chip model owns one :class:`Pin` per package pin it uses and returns them
from ``subparts()``, so the solver stamps the pins and the chip itself stamps
nothing. In ``sample(t, sol)`` the chip reads its inputs with
``pin.read(sol)``; in ``update(t)`` it drives outputs with ``pin.drive(1)``,
``pin.drive(0)`` or ``pin.release()`` and returns True if any pin changed.

Electrical model of one pin (all on the pin's node):

* **driver**: Thevenin source, ``V_OH`` (or the supply node) behind
  ``r_high`` when driving 1, ``V_OL`` = ground behind ``r_low`` when
  driving 0. When released (tri-state) the same branch stamps 1 GOhm to ground
  (input leakage), so the branch count never changes (INTERFACES.md sec. 3).
* **pull-up / pull-down**: a conductance to the supply (or to ground), active
  in every mode, as in real pads.
* **input**: :class:`LogicLevels` turns the node voltage into 0/1 with
  VIL/VIH thresholds and optional Schmitt hysteresis. A voltage between VIL
  and VIH is reported as *indeterminate* so a floating input is visible.

Helpers: :class:`LogicBus` (a group of pins as one integer) and the bit-level
:class:`SpiMaster` / :class:`SpiSlave` state machines that chip models can
embed. Default numbers come from ``sim.params.RP2040`` (RP2040 datasheet
sec. 5.5.3).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

from sim import params
from sim.parts import Part

_RP = params.RP2040
#: High-Z leakage resistance stamped on the driver branch when released (ohm).
R_HIGHZ = 1e9


# ---------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------
@dataclass
class LogicLevels:
    """Input thresholds of a pin.

    Args:
        vil: highest voltage read as 0 (V).
        vih: lowest voltage read as 1 (V).
        hyst: Schmitt hysteresis width (V). With ``hyst > 0`` the input
            switches at ``mid + hyst/2`` rising and ``mid - hyst/2`` falling,
            where ``mid = (vil + vih) / 2``. With 0 it switches at ``mid``.
    """
    vil: float = _RP["VIL_max"]          # 0.8 V, RP2040 DS sec 5.5.3
    vih: float = _RP["VIH_min"]          # 2.0 V, RP2040 DS sec 5.5.3
    hyst: float = _RP["schmitt_hyst"]    # 0.2 V [est], Schmitt on by default

    def __post_init__(self):
        if self.vil > self.vih:
            raise ValueError(f"VIL {self.vil} > VIH {self.vih}")

    @classmethod
    def cmos(cls, vdd: float, hyst: float = 0.0) -> "LogicLevels":
        """Generic CMOS input: VIL = 0.3*VDD, VIH = 0.7*VDD."""
        return cls(0.3 * vdd, 0.7 * vdd, hyst)

    @property
    def mid(self) -> float:
        return 0.5 * (self.vil + self.vih)

    def read(self, v: float, prev: int | None = None) -> int:
        """Logic value of voltage ``v``; ``prev`` is the last value (for hysteresis)."""
        if v >= self.vih:
            return 1
        if v <= self.vil:
            return 0
        if self.hyst > 0 and prev is not None:
            thr = self.mid + (-self.hyst / 2 if prev else self.hyst / 2)
            return 1 if v >= thr else 0
        return 1 if v >= self.mid else 0

    def valid(self, v: float) -> bool:
        """True when ``v`` is a legal level (<= VIL or >= VIH)."""
        return v <= self.vil or v >= self.vih


# ---------------------------------------------------------------------------
# Pin
# ---------------------------------------------------------------------------
class Pin(Part):
    """One digital pad: tri-state Thevenin driver, pulls and an input buffer.

    Args:
        name: part name, conventionally ``"U1.GPIO22"``.
        node: the net / pad node the pin sits on.
        vdd: supply for the high level. A float is a fixed V_OH; a node name
            makes the driver and pull-up hang off that supply node, so the pin
            draws its current from the rail and follows it when unpowered.
        gnd: node for the low level (default ground).
        levels: input thresholds (:class:`LogicLevels`).
        r_high / r_low: output resistance when driving 1 / 0 (ohm). Default
            RP2040 at 4 mA drive (``params.RP2040['rout_high'/'rout_low']``).
        pull: ``None``, ``"up"`` or ``"down"``.
        r_pull: pull resistance (ohm), default RP2040 typical 65 k.
        drive: initial output: ``None`` (high-Z), 0 or 1.
    """

    branches = 1

    def __init__(self, name: str, node: str, vdd: float | str = 3.3, gnd: str = "0",
                 levels: LogicLevels | None = None,
                 r_high: float = _RP["rout_high"][_RP["drive_default_mA"]],
                 r_low: float = _RP["rout_low"][_RP["drive_default_mA"]],
                 pull: str | None = None, r_pull: float = _RP["pull_typ_R"],
                 drive: int | None = None):
        nodes = (node,) + ((vdd,) if isinstance(vdd, str) else ()) + \
                ((gnd,) if gnd not in ("0", "GND", "gnd") else ())
        super().__init__(name, nodes)
        self.node, self.vdd, self.gnd = node, vdd, gnd
        self.levels = levels or LogicLevels()
        self.r_high, self.r_low, self.r_pull = float(r_high), float(r_low), float(r_pull)
        self._check_pull(pull)
        self.pull = pull
        self.out: int | None = None if drive is None else int(bool(drive))
        self.value: int | None = None     # last logic value read
        self.voltage: float = 0.0         # last voltage read
        self.indeterminate = False        # last read was between VIL and VIH
        self._changed = False

    # ---- control (call from the chip's update) ---------------------------
    @staticmethod
    def _check_pull(pull):
        if pull not in (None, "up", "down"):
            raise ValueError(f"pull must be None, 'up' or 'down', not {pull!r}")

    def drive(self, level: int | bool | None) -> bool:
        """Drive 0/1, or ``None`` to release. Returns True if the output changed."""
        new = None if level is None else int(bool(level))
        changed = new != self.out
        self.out = new
        self._changed |= changed
        return changed

    def release(self) -> bool:
        """Tri-state the driver (input mode)."""
        return self.drive(None)

    def set_pull(self, pull: str | None) -> bool:
        """Change the pull (``None``/``"up"``/``"down"``); True if it changed."""
        self._check_pull(pull)
        changed = pull != self.pull
        self.pull = pull
        self._changed |= changed
        return changed

    def set_strength(self, r_high: float, r_low: float | None = None) -> None:
        """Change the output resistance (e.g. RP2040 DRIVE 2/4/8/12 mA)."""
        self.r_high = float(r_high)
        self.r_low = float(r_low if r_low is not None else r_high)
        self._changed = True

    def take_changed(self) -> bool:
        """True if drive/pull changed since the last call (then clears the flag)."""
        c, self._changed = self._changed, False
        return c

    @property
    def driving(self) -> bool:
        return self.out is not None

    # ---- input (call from the chip's sample) -------------------------------
    def read(self, sol) -> int:
        """Read the pin voltage from ``sol`` and return its logic value."""
        v = sol.v(self.node)
        if isinstance(self.vdd, str) or self.gnd not in ("0", "GND", "gnd"):
            v -= sol.v(self.gnd)
        self.voltage = v
        self.indeterminate = not self.levels.valid(v)
        self.value = self.levels.read(v, self.value)
        return self.value

    # ---- solver side -------------------------------------------------------
    def stamp(self, ctx) -> None:
        n, gnd = self.node, self.gnd
        fixed = not isinstance(self.vdd, str)
        # driver branch
        if self.out == 1:
            if fixed:
                ctx.add_vsource(n, gnd, float(self.vdd), 0, self.r_high)
            else:
                ctx.add_vsource(n, self.vdd, 0.0, 0, self.r_high)
        elif self.out == 0:
            ctx.add_vsource(n, gnd, 0.0, 0, self.r_low)
        else:
            ctx.add_vsource(n, gnd, 0.0, 0, R_HIGHZ)
        # pulls
        if self.pull == "down":
            ctx.add_conductance(n, gnd, 1.0 / self.r_pull)
        elif self.pull == "up":
            g = 1.0 / self.r_pull
            if fixed:
                ctx.add_conductance(n, gnd, g)
                ctx.add_current(gnd, n, g * float(self.vdd) * ctx.srcfact)
            else:
                ctx.add_conductance(n, self.vdd, g)

    def pull_current(self, sol) -> float:
        """Current (A) flowing from the pin node into the pull resistor."""
        v = sol.v(self.node)
        if self.pull == "down":
            return (v - sol.v(self.gnd)) / self.r_pull
        if self.pull == "up":
            vs = float(self.vdd) + sol.v(self.gnd) if not isinstance(self.vdd, str) \
                else sol.v(self.vdd)
            return (v - vs) / self.r_pull
        return 0.0

    def pin_current(self, sol) -> float:
        """Total current (A) flowing from the net into the pin (driver + pull)."""
        return sol.i(self, 0) + self.pull_current(sol)

    def currents(self, sol):
        i_drv, i_pull = sol.i(self, 0), self.pull_current(sol)
        out = [i_drv + i_pull]
        if isinstance(self.vdd, str):
            to_vdd = -i_drv if self.out == 1 else 0.0
            to_vdd += -i_pull if self.pull == "up" else 0.0
            out.append(to_vdd)
        if len(self.nodes) > len(out):
            out.append(-sum(out))
        return out

    def __repr__(self) -> str:
        st = {None: "Z", 0: "0", 1: "1"}[self.out]
        return f"Pin({self.name!r}, {self.node!r}, out={st}, pull={self.pull})"


# ---------------------------------------------------------------------------
# Bus
# ---------------------------------------------------------------------------
class LogicBus:
    """An ordered group of pins handled as one integer (bit 0 = ``pins[0]``)."""

    def __init__(self, pins: Sequence[Pin]):
        self.pins = list(pins)

    def __len__(self) -> int:
        return len(self.pins)

    def __iter__(self):
        return iter(self.pins)

    def read(self, sol) -> int:
        """Read every pin and pack the bits."""
        return sum(p.read(sol) << k for k, p in enumerate(self.pins))

    def indeterminate(self) -> list[Pin]:
        """Pins whose last read was between VIL and VIH."""
        return [p for p in self.pins if p.indeterminate]

    def drive(self, value: int | None) -> bool:
        """Drive ``value`` on all pins (``None`` releases them); True if any changed."""
        changed = False
        for k, p in enumerate(self.pins):
            changed |= p.drive(None if value is None else (value >> k) & 1)
        return changed

    def release(self) -> bool:
        return self.drive(None)


# ---------------------------------------------------------------------------
# Bit-level SPI
# ---------------------------------------------------------------------------
class SpiMaster:
    """Bit-banged SPI master that a chip model runs from its sample/update hooks.

    Usage inside a chip::

        spi = SpiMaster(sck, mosi, miso, cs, freq=1e6)
        spi.start(t, b"\\x9f\\x00\\x00\\x00", done=lambda rx: ...)
        # sample(t, sol): return spi.poll(t, sol)
        # update(t):      return spi.take_changed()

    Each clock half period has an edge action and a *settle* point halfway
    to the next edge. The settle point is a solver breakpoint so a slave can
    see the edge and set up its output before the master samples it.

    ``cs`` may be None when the caller handles chip select itself. MSB first.
    """

    def __init__(self, sck: Pin, mosi: Pin | None, miso: Pin | None, cs: Pin | None = None,
                 freq: float = 1e6, mode: int = 0, cs_active: int = 0):
        if mode not in (0, 1, 2, 3):
            raise ValueError("SPI mode must be 0..3")
        self.sck, self.mosi, self.miso, self.cs = sck, mosi, miso, cs
        self.freq, self.cpol, self.cpha = float(freq), mode >> 1, mode & 1
        self.cs_active = cs_active
        self._actions: list[tuple[float, Callable]] = []
        self.rx = bytearray()
        self.busy = False
        self._done: Callable[[bytes], None] | None = None
        self._rx_bits: list[int] = []
        self.misreads = 0      # MISO samples that were indeterminate
        self.idle()

    @property
    def half(self) -> float:
        return 0.5 / self.freq

    def idle(self) -> None:
        """Put the bus in its idle state (CS inactive, SCK at CPOL)."""
        self.sck.drive(self.cpol)
        if self.cs is not None:
            self.cs.drive(1 - self.cs_active)

    def take_changed(self) -> bool:
        """True if any master pin changed since the last call."""
        ch = False
        for p in (self.sck, self.mosi, self.cs):
            if p is not None:
                ch |= p.take_changed()
        return ch

    def start(self, t: float, data: bytes | Iterable[int],
              done: Callable[[bytes], None] | None = None, hold_cs: bool = False) -> float:
        """Queue a transfer of ``data`` starting at ``t``; returns its end time.

        ``done(rx)`` is called after the last edge with the bytes read from
        MISO. With ``hold_cs`` CS stays active after the transfer.
        """
        if self.busy:
            raise RuntimeError("SPI transfer already in progress")
        data = bytes(data)
        h = self.half
        self.busy, self._done, self.rx, self._rx_bits = True, done, bytearray(), []
        acts: list[tuple[float, Callable]] = []
        tt = t
        if self.cs is not None:
            acts.append((tt, lambda sol: self.cs.drive(self.cs_active)))
            tt += h
        bits = [(byte >> (7 - k)) & 1 for byte in data for k in range(8)]
        for k, bit in enumerate(bits):
            lead, trail = 1 - self.cpol, self.cpol
            if self.cpha == 0:
                # data valid before the leading edge, sample on leading, shift on trailing
                acts.append((tt, lambda sol, b=bit: self._set_mosi(b)))
                tt += h
                acts.append((tt, lambda sol, lv=lead: self._edge(lv, sol, sample=True)))
                tt += h
                acts.append((tt, lambda sol, lv=trail: self._edge(lv, sol, sample=False)))
            else:
                # shift on leading, sample on trailing
                acts.append((tt, lambda sol, lv=lead, b=bit: (self._edge(lv, sol, False),
                                                              self._set_mosi(b))))
                tt += h
                acts.append((tt, lambda sol, lv=trail: self._edge(lv, sol, sample=True)))
                tt += h
        if not hold_cs and self.cs is not None:
            tt += h
            acts.append((tt, lambda sol: self.cs.drive(1 - self.cs_active)))
        acts.append((tt, lambda sol: self._finish()))
        self._actions = acts
        return tt

    def _set_mosi(self, bit: int) -> None:
        if self.mosi is not None:
            self.mosi.drive(bit)

    def _edge(self, level: int, sol, sample: bool) -> None:
        if sample and self.miso is not None:
            self._rx_bits.append(self.miso.read(sol))
            self.misreads += self.miso.indeterminate
            if len(self._rx_bits) == 8:
                self.rx.append(sum(b << (7 - k) for k, b in enumerate(self._rx_bits)))
                self._rx_bits = []
        self.sck.drive(level)

    def _finish(self) -> None:
        self.busy = False
        if self._done is not None:
            self._done(bytes(self.rx))

    def poll(self, t: float, sol) -> float | None:
        """Run every action due at ``t``; return the next time the solver must stop."""
        eps = 1e-15 + 1e-9 * self.half
        last = None
        while self._actions and self._actions[0][0] <= t + eps:
            last, fn = self._actions.pop(0)
            fn(sol)
        if not self._actions:
            return None
        nxt = self._actions[0][0]
        if last is not None:
            settle = last + 0.5 * (nxt - last)
            if settle > t + eps:
                return settle
        return nxt


class SpiSlave:
    """Reactive SPI slave: watches CS/SCK edges on sampled pins, MSB first.

    Args:
        on_select(): called when CS becomes active; returns the first byte to
            send (or None for 0xFF).
        on_byte(rx): called after each full byte; returns the next byte to
            send (or None for 0xFF).
        on_deselect(): called when CS goes inactive.

    The chip model calls ``poll(sol)`` from its ``sample`` hook and returns
    ``take_changed()`` from ``update``. MISO is released while CS is inactive.
    """

    def __init__(self, sck: Pin, mosi: Pin, miso: Pin | None, cs: Pin | None,
                 mode: int = 0, cs_active: int = 0,
                 on_select: Callable[[], int | None] | None = None,
                 on_byte: Callable[[int], int | None] | None = None,
                 on_deselect: Callable[[], None] | None = None):
        self.sck, self.mosi, self.miso, self.cs = sck, mosi, miso, cs
        self.cpol, self.cpha, self.cs_active = mode >> 1, mode & 1, cs_active
        self.on_select, self.on_byte, self.on_deselect = on_select, on_byte, on_deselect
        self.selected = cs is None
        self._sck_prev = self.cpol
        self._bits: list[int] = []
        self._tx = 0xFF
        self._tx_bit = 0
        self.received = bytearray()   # every byte seen since the last select

    def take_changed(self) -> bool:
        return self.miso.take_changed() if self.miso is not None else False

    def _load(self, byte: int | None) -> None:
        self._tx = 0xFF if byte is None else int(byte) & 0xFF
        self._tx_bit = 0

    def _shift_out(self) -> None:
        if self.miso is not None and self._tx_bit < 8:
            self.miso.drive((self._tx >> (7 - self._tx_bit)) & 1)
            self._tx_bit += 1

    def poll(self, sol) -> None:
        """Read CS/SCK/MOSI from ``sol`` and react to any edge."""
        if self.cs is not None:
            active = self.cs.read(sol) == self.cs_active
            if active and not self.selected:
                self.selected, self._bits, self.received = True, [], bytearray()
                self._sck_prev = self.cpol
                self._load(self.on_select() if self.on_select else None)
                if self.cpha == 0:
                    self._shift_out()
            elif not active and self.selected:
                self.selected = False
                if self.miso is not None:
                    self.miso.release()
                if self.on_deselect:
                    self.on_deselect()
                return
        if not self.selected:
            return
        sck = self.sck.read(sol)
        if sck == self._sck_prev:
            return
        self._sck_prev = sck
        leading = sck != self.cpol
        if leading == (self.cpha == 0):
            self._bits.append(self.mosi.read(sol))
            if len(self._bits) == 8:
                rx = sum(b << (7 - k) for k, b in enumerate(self._bits))
                self._bits = []
                self.received.append(rx)
                self._load(self.on_byte(rx) if self.on_byte else None)
                if self.cpha == 1:
                    return
        else:
            self._shift_out()


__all__ = ["LogicLevels", "Pin", "LogicBus", "SpiMaster", "SpiSlave", "R_HIGHZ"]
