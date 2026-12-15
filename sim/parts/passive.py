"""Passive and source parts: R, C, L, diode, switch, PTC fuse, crystal, connector pin.

Each class stamps its own I-V equation (see ``sim/INTERFACES.md``). Reactive
parts use companion models: backward Euler or trapezoidal, as the solver asks
per step. Datasheet values come from ``sim.params``.
"""

from __future__ import annotations

import bisect
import math
from typing import Callable, Sequence

from sim import params
from sim.parts import Part

#: Thermal voltage kT/q at 27 degC (V).
VT_300K = 1.380649e-23 * 300.15 / 1.602176634e-19


# ---------------------------------------------------------------------------
# Waveforms
# ---------------------------------------------------------------------------
class PWL:
    """Piece-wise linear waveform f(t); holds the end values outside the points."""

    def __init__(self, points: Sequence[tuple[float, float]]):
        pts = sorted((float(t), float(v)) for t, v in points)
        if not pts:
            raise ValueError("PWL needs at least one point")
        self.ts = [p[0] for p in pts]
        self.vs = [p[1] for p in pts]
        self.breakpoints = list(self.ts)

    def __call__(self, t: float) -> float:
        ts, vs = self.ts, self.vs
        if t <= ts[0]:
            return vs[0]
        if t >= ts[-1]:
            return vs[-1]
        k = bisect.bisect_right(ts, t)
        t0, t1, v0, v1 = ts[k - 1], ts[k], vs[k - 1], vs[k]
        return v0 if t1 == t0 else v0 + (v1 - v0) * (t - t0) / (t1 - t0)


def pwl(points: Sequence[tuple[float, float]]) -> PWL:
    """Piece-wise linear waveform from ``[(t, v), ...]``."""
    return PWL(points)


def ramp(t0: float, t1: float, v0: float, v1: float) -> PWL:
    """Linear ramp from v0 at t0 to v1 at t1."""
    return PWL([(t0, v0), (t1, v1)])


def step(t0: float, v0: float, v1: float, rise: float = 1e-9) -> PWL:
    """Step from v0 to v1 at t0 with a short linear edge."""
    return PWL([(t0, v0), (t0 + rise, v1)])


def _value(w, t: float) -> float:
    return float(w(t)) if callable(w) else float(w)


def _next_corner(w, t: float) -> float | None:
    bps = getattr(w, "breakpoints", None)
    if not bps:
        return None
    k = bisect.bisect_right(bps, t)
    return bps[k] if k < len(bps) else None


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------
class VSource(Part):
    """Voltage source V(a)-V(b) = v(t), with optional series resistance ``r``.

    The branch current flows from a through the source to b, so a source
    delivering power reports a negative current (SPICE sign).
    """

    branches = 1

    def __init__(self, name: str, a: str, b: str, v: float | Callable[[float], float],
                 r: float = 0.0):
        super().__init__(name, (a, b))
        self.v, self.r = v, float(r)

    def set(self, v) -> None:
        """Change the value (float or f(t)); takes effect on the next step."""
        self.v = v

    def stamp(self, ctx) -> None:
        ctx.add_vsource(self.nodes[0], self.nodes[1], _value(self.v, ctx.t), 0, self.r)

    def next_breakpoint(self, t: float) -> float | None:
        return _next_corner(self.v, t)


class ISource(Part):
    """Current source: i(t) amps from a, through the source, to b."""

    def __init__(self, name: str, a: str, b: str, i: float | Callable[[float], float]):
        super().__init__(name, (a, b))
        self.i = i

    def set(self, i) -> None:
        self.i = i

    def stamp(self, ctx) -> None:
        ctx.add_current(self.nodes[0], self.nodes[1], _value(self.i, ctx.t) * ctx.srcfact)

    def next_breakpoint(self, t: float) -> float | None:
        return _next_corner(self.i, t)

    def currents(self, sol):
        i = _value(self.i, sol.t)
        return [i, -i]


# ---------------------------------------------------------------------------
# Linear passives
# ---------------------------------------------------------------------------
class Resistor(Part):
    """Ideal resistor R (ohm). ``tol`` is kept for corner analyses."""

    def __init__(self, name: str, a: str, b: str, r: float, tol: float = 0.0):
        super().__init__(name, (a, b))
        if r <= 0:
            raise ValueError(f"{name}: resistance must be > 0")
        self.r, self.tol = float(r), tol

    def stamp(self, ctx) -> None:
        ctx.add_conductance(self.nodes[0], self.nodes[1], 1.0 / self.r)

    def currents(self, sol):
        i = sol.vd(*self.nodes) / self.r
        return [i, -i]


class Capacitor(Part):
    """Capacitor C (F) with optional ESR (ohm) and initial voltage ``ic``.

    Open circuit in DC. In a transient it is replaced by its companion model:
    BE ``i = C/dt (v - v_prev)``, trapezoid ``i = 2C/dt (v - v_prev) - i_prev``.
    """

    def __init__(self, name: str, a: str, b: str, c: float, esr: float = 0.0,
                 ic: float | None = None):
        super().__init__(name, (a, b))
        self.c, self.esr, self.ic = float(c), float(esr), ic
        self._mid = f"{name}.esr" if esr > 0 else a
        if esr > 0:
            self.internal = (self._mid,)
        self._v = 0.0 if ic is None else float(ic)   # capacitor voltage at last accept
        self._i = 0.0                                # capacitor current at last accept

    def _companion(self, dt: float, method: str) -> tuple[float, float]:
        """(geq, ieq) such that i = geq*v + ieq."""
        if method == "trap":
            g = 2.0 * self.c / dt
            return g, -(g * self._v + self._i)
        g = self.c / dt
        return g, -g * self._v

    def stamp(self, ctx) -> None:
        a, b = self.nodes
        if self.esr > 0:
            ctx.add_conductance(a, self._mid, 1.0 / self.esr)
        if ctx.mode == "dc":
            return
        g, ieq = self._companion(ctx.dt, ctx.method)
        ctx.add_conductance(self._mid, b, g)
        ctx.add_current(self._mid, b, ieq)

    def init(self, sol, uic: bool) -> None:
        if uic:
            self._v = 0.0 if self.ic is None else float(self.ic)
            self._i = 0.0

    def accept(self, sol) -> None:
        v = sol.vd(self._mid, self.nodes[1])
        if sol.mode == "dc":
            self._i = 0.0
        else:
            g, ieq = self._companion(sol.dt, sol.method)
            self._i = g * v + ieq
        self._v = v

    def currents(self, sol):
        if self.esr > 0:
            i = sol.vd(self.nodes[0], self._mid) / self.esr
        else:
            i = self._i
        return [i, -i]

    @property
    def voltage(self) -> float:
        """Capacitor voltage at the last accepted point."""
        return self._v


class Inductor(Part):
    """Inductor L (H) with series DC resistance ``dcr`` and initial current ``ic``.

    Short (``dcr``) in DC; companion model in a transient. Branch current flows a -> b.
    """

    branches = 1

    def __init__(self, name: str, a: str, b: str, l: float, dcr: float = 0.0, ic: float = 0.0):
        super().__init__(name, (a, b))
        self.l, self.dcr, self.ic = float(l), float(dcr), float(ic)
        self._i = float(ic)
        self._vl = 0.0

    def stamp(self, ctx) -> None:
        a, b = self.nodes
        if ctx.mode == "dc":
            ctx.add_vsource(a, b, 0.0, 0, self.dcr)
        elif ctx.method == "trap":
            z = 2.0 * self.l / ctx.dt
            ctx.add_vsource(a, b, -z * self._i - self._vl, 0, z + self.dcr)
        else:
            z = self.l / ctx.dt
            ctx.add_vsource(a, b, -z * self._i, 0, z + self.dcr)

    def init(self, sol, uic: bool) -> None:
        if uic:
            self._i, self._vl = self.ic, 0.0

    def accept(self, sol) -> None:
        self._i = sol.i(self, 0)
        self._vl = 0.0 if sol.mode == "dc" else sol.vd(*self.nodes) - self.dcr * self._i


# ---------------------------------------------------------------------------
# Nonlinear
# ---------------------------------------------------------------------------
class Diode(Part):
    """Shockley diode ``I = Is (exp(V/(n Vt)) - 1)`` with optional series ``rs``.

    Above ``i_lin`` amps the exponential continues as its tangent line so that
    Newton never overflows; that region is far outside normal operation.
    """

    nonlinear = True

    def __init__(self, name: str, anode: str, cathode: str, is_: float = 1e-14,
                 n: float = 1.0, rs: float = 0.0, temp_c: float = 27.0, i_lin: float = 1e3):
        super().__init__(name, (anode, cathode))
        self.is_, self.n, self.rs = float(is_), float(n), float(rs)
        self.nvt = self.n * 1.380649e-23 * (temp_c + 273.15) / 1.602176634e-19
        self._v_lin = self.nvt * math.log(i_lin / self.is_ + 1.0)
        self._j = f"{name}.j" if rs > 0 else anode
        if rs > 0:
            self.internal = (self._j,)

    def iv(self, vd: float) -> tuple[float, float]:
        """Junction (current, conductance) at junction voltage vd."""
        if vd > self._v_lin:
            e = math.exp(self._v_lin / self.nvt)
            g = self.is_ * e / self.nvt
            return self.is_ * (e - 1.0) + g * (vd - self._v_lin), g
        e = math.exp(max(vd, -50 * self.nvt) / self.nvt)
        return self.is_ * (e - 1.0), self.is_ * e / self.nvt

    def stamp(self, ctx) -> None:
        a, k = self.nodes
        if self.rs > 0:
            ctx.add_conductance(a, self._j, 1.0 / self.rs)
        vd = ctx.vd(self._j, k)
        i, g = self.iv(vd)
        g += ctx.gmin
        i += ctx.gmin * vd
        ctx.add_conductance(self._j, k, g)
        ctx.add_current(self._j, k, i - g * vd)

    def currents(self, sol):
        i = self.iv(sol.vd(self._j, self.nodes[1]))[0]
        return [i, -i]

    def vf(self, i: float) -> float:
        """Forward voltage at current i, including rs."""
        return self.nvt * math.log(i / self.is_ + 1.0) + i * self.rs


class Switch(Part):
    """Two-state switch: ``r_on`` when closed, ``r_off`` when open."""

    def __init__(self, name: str, a: str, b: str, closed: bool = False,
                 r_on: float = 0.05, r_off: float = 1e9):
        super().__init__(name, (a, b))
        self.closed, self.r_on, self.r_off = bool(closed), float(r_on), float(r_off)

    def set(self, closed: bool) -> None:
        self.closed = bool(closed)

    def press(self) -> None:
        self.set(True)

    def release(self) -> None:
        self.set(False)

    def toggle(self) -> None:
        self.set(not self.closed)

    @property
    def r(self) -> float:
        return self.r_on if self.closed else self.r_off

    def stamp(self, ctx) -> None:
        ctx.add_conductance(self.nodes[0], self.nodes[1], 1.0 / self.r)

    def currents(self, sol):
        i = sol.vd(*self.nodes) / self.r
        return [i, -i]


class Button(Switch):
    """Momentary push button (normally open). ``r_on`` default per tact-switch contact."""

    def __init__(self, name: str, a: str, b: str, r_on: float = 0.1, r_off: float = 1e9):
        super().__init__(name, a, b, False, r_on, r_off)


class ConnectorPin(Resistor):
    """One connector contact: ``r_contact`` ohm, current rating ``i_rated`` A.

    ``mated=False`` models an unplugged contact (open).
    """

    R_OPEN = 1e12

    def __init__(self, name: str, a: str, b: str, r_contact: float = 0.03,
                 i_rated: float | None = None, mated: bool = True):
        super().__init__(name, a, b, r_contact)
        self.r_contact, self.i_rated, self.mated = float(r_contact), i_rated, mated
        self.set_mated(mated)

    def set_mated(self, mated: bool) -> None:
        self.mated = bool(mated)
        self.r = self.r_contact if self.mated else self.R_OPEN

    def report(self, sol):
        out = super().report(sol)
        i = abs(self.currents(sol)[0])
        out["over_rating"] = bool(self.i_rated is not None and i > self.i_rated)
        return out


# ---------------------------------------------------------------------------
# PTC resettable fuse
# ---------------------------------------------------------------------------
class PTCFuse(Part):
    """Polymer PTC fuse with a lumped thermal model.

    Electrical: a resistor R(T). Below the switching temperature ``t_switch``
    R rises linearly from ``r_cold`` to ``2*r_cold``; above it R grows as
    ``exp((T - t_switch)/k_sw)`` (capped at ``r_max``), which latches the trip.

    Thermal: ``C_th dT/dt = P - (T - T_amb)/R_th``. ``R_th`` is set so the
    steady state reaches ``t_switch`` at the midpoint of I_hold and I_trip
    (holds at I_hold, trips at I_trip). ``C_th`` is set so a fault of
    ``t_trip[0]`` amps reaches ``t_switch`` in ``t_trip[1]`` seconds.
    """

    def __init__(self, name: str, a: str, b: str, i_hold: float, i_trip: float,
                 r_min: float, r1_max: float | None = None, t_trip: tuple[float, float] = (8.0, 0.3),
                 v_max: float | None = None, p_tripped: float | None = None,
                 t_amb: float = 23.0, r_cold: float | None = None,
                 t_switch: float = 125.0, k_sw: float = 2.0, r_max: float = 1e5):
        super().__init__(name, (a, b))
        self.i_hold, self.i_trip, self.r_min, self.r1_max = i_hold, i_trip, r_min, r1_max
        self.v_max, self.p_tripped, self.t_trip_spec = v_max, p_tripped, t_trip
        self.t_amb, self.t_switch, self.k_sw, self.r_max = t_amb, t_switch, k_sw, r_max
        self.r_cold = float(r_cold if r_cold is not None else r_min)
        self.r_sw = 2.0 * self.r_cold                      # [est] R just before trip
        dT = t_switch - t_amb
        i_crit = 0.5 * (i_hold + i_trip)
        self.r_th = dT / (i_crit ** 2 * self.r_sw)         # K/W
        i_f, t_f = t_trip
        p_f = i_f ** 2 * 0.5 * (self.r_cold + self.r_sw)
        frac = dT / (p_f * self.r_th)
        if frac >= 1.0:
            raise ValueError(f"{name}: t_trip fault current too low to trip")
        self.tau = -t_f / math.log(1.0 - frac)
        self.c_th = self.tau / self.r_th                   # J/K
        self.temp = t_amb
        self.trip_time: float | None = None

    @classmethod
    def from_params(cls, name: str, a: str, b: str, p: dict, **kw) -> "PTCFuse":
        """Build from a ``sim.params`` PTC dict (e.g. ``params.PTC_1206L150``)."""
        return cls(name, a, b, i_hold=p["I_hold"], i_trip=p["I_trip"], r_min=p["R_min"],
                   r1_max=p.get("R1_max"), t_trip=tuple(p.get("t_trip", (8.0, 0.3))),
                   v_max=p.get("V_max"), p_tripped=p.get("P_tripped"), **kw)

    def resistance(self, temp: float | None = None) -> float:
        """R at temperature ``temp`` (default: present temperature)."""
        T = self.temp if temp is None else temp
        if T <= self.t_switch:
            x = max(T - self.t_amb, 0.0) / (self.t_switch - self.t_amb)
            return self.r_cold * (1.0 + x)
        arg = min((T - self.t_switch) / self.k_sw, math.log(self.r_max / self.r_sw))
        return self.r_sw * math.exp(arg)

    @property
    def tripped(self) -> bool:
        return self.temp > self.t_switch

    def i_hold_at(self, t_amb: float | None = None) -> float:
        """Hold current derated for ambient temperature (params ``derate_per_C`` style, 0.7 %/K)."""
        ta = self.t_amb if t_amb is None else t_amb
        return self.i_hold * max(0.0, 1.0 - 0.007 * (ta - 23.0))

    def stamp(self, ctx) -> None:
        ctx.add_conductance(self.nodes[0], self.nodes[1], 1.0 / self.resistance())

    def init(self, sol, uic: bool) -> None:
        self.temp, self.trip_time = self.t_amb, None

    def accept(self, sol) -> None:
        if sol.mode == "dc" or sol.dt <= 0:
            return
        v = sol.vd(*self.nodes)
        i = v / self.resistance()
        # Integrate T over the step in sub-steps of <= 0.25 K: constant current
        # while cold, constant voltage once tripped (the fuse then dominates).
        t_left, T = sol.dt, self.temp
        for _ in range(4000):
            if t_left <= 0:
                break
            R = self.resistance(T)
            p = v * v / R if T > self.t_switch else i * i * R
            dTdt = (p - (T - self.t_amb) / self.r_th) / self.c_th
            h = t_left if dTdt == 0 else min(t_left, 0.25 / abs(dTdt))
            T += dTdt * h
            t_left -= h
        self.temp = T
        if self.trip_time is None and self.tripped:
            self.trip_time = sol.t
            circ = getattr(self, "circuit", None)
            if circ is not None:
                circ.note(sol.t, f"{self.name} tripped (I={i:.3g} A)")

    def max_dt(self, t: float) -> float | None:
        return self.tau / 200.0

    def currents(self, sol):
        i = sol.vd(*self.nodes) / self.resistance()
        return [i, -i]

    def report(self, sol):
        out = super().report(sol)
        out.update(temp_C=self.temp, R=self.resistance(), tripped=self.tripped,
                   hold_margin=self.i_hold_at() / max(abs(out["I"][self.nodes[0]]), 1e-15))
        return out


# ---------------------------------------------------------------------------
# Crystal (Butterworth-Van Dyke)
# ---------------------------------------------------------------------------
class Crystal(Part):
    """Quartz crystal as BVD: C0 in parallel with Rm-Lm-Cm.

    ``c1`` is the motional capacitance; when not given it is an estimate
    (4 fF, typical for a 12 MHz AT-cut fundamental [est]). Lm follows from f.
    """

    def __init__(self, name: str, a: str, b: str, f: float, esr: float = 50.0,
                 c0: float = 3e-12, c1: float = 4e-15, cl: float | None = None):
        super().__init__(name, (a, b))
        self.f, self.esr, self.c0, self.c1, self.cl = f, esr, c0, c1, cl
        self.lm = 1.0 / ((2 * math.pi * f) ** 2 * c1)
        n1, n2 = f"{name}.m1", f"{name}.m2"
        self._c0 = Capacitor(f"{name}.C0", a, b, c0)
        self._rm = Resistor(f"{name}.Rm", a, n1, esr)
        self._lm = Inductor(f"{name}.Lm", n1, n2, self.lm)
        self._cm = Capacitor(f"{name}.Cm", n2, b, c1)

    @classmethod
    def from_params(cls, name: str, a: str, b: str, p: dict, **kw) -> "Crystal":
        """Build from a ``sim.params`` crystal dict (e.g. ``params.ABM8_272``)."""
        return cls(name, a, b, f=p["f"], esr=p.get("ESR_max", 50.0), c0=p.get("C0", 3e-12),
                   cl=p.get("CL"), **kw)

    def subparts(self) -> list[Part]:
        return [self._c0, self._rm, self._lm, self._cm]

    def stamp(self, ctx) -> None:  # pragma: no cover - parent of subparts is not stamped
        pass

    def currents(self, sol):
        i = self._c0.currents(sol)[0] + self._rm.currents(sol)[0]
        return [i, -i]

    @staticmethod
    def load_capacitance(c1: float, c2: float, stray: float) -> float:
        """Pierce load: C1*C2/(C1+C2) + stray (same as ``params.crystal_load_capacitance``)."""
        return params.crystal_load_capacitance(c1, c2, stray)

    def pulling_ppm(self, c_load: float) -> float:
        """Frequency offset (ppm) at load ``c_load`` relative to the specified CL.

        Uses df/f = Cm / (2 (C0 + CL)). Positive means the crystal runs fast.
        """
        if self.cl is None:
            raise ValueError(f"{self.name}: no specified CL")
        f = lambda c: self.c1 / (2.0 * (self.c0 + c))  # noqa: E731
        return (f(c_load) - f(self.cl)) * 1e6

    @property
    def f_series(self) -> float:
        return 1.0 / (2 * math.pi * math.sqrt(self.lm * self.c1))


# Lower-case aliases matching the plan's function names.
resistor, capacitor, inductor, diode = Resistor, Capacitor, Inductor, Diode
switch, button, ptc_fuse, crystal, connector_pin = Switch, Button, PTCFuse, Crystal, ConnectorPin
vsource, isource = VSource, ISource

__all__ = ["PWL", "pwl", "ramp", "step", "VSource", "ISource", "Resistor", "Capacitor",
           "Inductor", "Diode", "Switch", "Button", "ConnectorPin", "PTCFuse", "Crystal",
           "resistor", "capacitor", "inductor", "diode", "switch", "button", "ptc_fuse",
           "crystal", "connector_pin", "vsource", "isource", "VT_300K"]
