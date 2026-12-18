"""Power parts: the USB-C source (charger/PC port + cable) and the MCP1826S LDO.

``UsbCSource``  - 5 V behind a cable resistance, optional source current limit,
                  Rp advertisement on CC (Type-C spec R2.x, Table 4-24) and Rd
                  detection with tCCDebounce before VBUS turns on.
``Mcp1826``     - MCP1826S-3302E/DB (U4) behavioural LDO: dropout vs load,
                  current limit, ground current, soft-start ramp, error-amp
                  pole (so load steps droop and the output-cap value matters),
                  junction temperature with SOT-223 theta_JA and thermal shutdown.

Both follow ``sim/INTERFACES.md`` section 3 (``stamp`` + behavioural hooks).
The LDO is registered for MPN ``MCP1826S*`` so ``build_board()`` maps U4.
Datasheet numbers come from ``sim.params.MCP1826S`` / ``USB_C_RECEPTACLE``;
the extra source-side numbers below cite their documents inline.
"""

from __future__ import annotations

import math

from sim import params
from sim.parts import Behavioral, Part

# ---------------------------------------------------------------------------
# Source-side constants (USB Type-C Cable and Connector Spec R2.x)
# ---------------------------------------------------------------------------
USB_C_SOURCE = {
    # Rp to a 4.75-5.5 V rail / to 3.3 V +/-5 %, Table 4-24 [DS]
    "Rp_5V": {"default": 56e3, "1.5A": 22e3, "3.0A": 10e3},
    "Rp_3V3": {"default": 36e3, "1.5A": 12e3, "3.0A": 4.7e3},
    # Source CC detection, Table 4-27 (Rp to 5 V shown): V < vRa -> Ra,
    # vRa..vOpen -> Rd (sink attached), > vOpen -> nothing attached [DS]
    "vRa_max": {"default": 0.20, "1.5A": 0.40, "3.0A": 0.80},
    "vOpen_min": {"default": 1.60, "1.5A": 1.60, "3.0A": 2.60},
    "tCCDebounce": (100e-3, 200e-3),   # s, attach debounce before VBUS on, Table 4-31 [DS]
    "vbus_rise": 1e-3,                 # s, 0->5 V ramp of a typical charger (tVBUSON <= 275 ms) [est]
    "cable_R": 0.10,                   # ohm VBUS+GND loop of a 1 m USB 2.0 C-C cable [est]
    "V_nom": 5.0, "V_range": (4.75, 5.5),  # V at the source receptacle, USB 2.0 Table 7-2 [DS]
}

ADVERTISED_A = {"default": 0.5, "1.5A": 1.5, "3.0A": 3.0}   # USB2 default port = 500 mA [DS]


# ---------------------------------------------------------------------------
# Smooth helpers (keep Newton happy at corners)
# ---------------------------------------------------------------------------
def smin(a: float, b: float, eps: float) -> float:
    """Smooth min(a, b) with a corner of width ``eps``."""
    return 0.5 * (a + b - math.sqrt((a - b) ** 2 + eps * eps))


def smax0(x: float, eps: float) -> float:
    """Smooth max(x, 0)."""
    return 0.5 * (x + math.sqrt(x * x + eps * eps))


def classify_cc(v_cc: float) -> str:
    """Sink-side reading of the CC voltage across Rd (Table 4-36 vRd windows).

    Returns ``"default"``, ``"1.5A"``, ``"3.0A"``, ``"open"`` or ``"invalid"``.
    """
    p = params.USB_C_RECEPTACLE
    if v_cc < p["vRd_default"][0]:
        return "open"
    for key, win in (("default", p["vRd_default"]), ("1.5A", p["vRd_1A5"]),
                     ("3.0A", p["vRd_3A0"])):
        if win[0] <= v_cc <= win[1]:
            return key
    return "invalid"


# ---------------------------------------------------------------------------
# USB-C source
# ---------------------------------------------------------------------------
class UsbCSource(Behavioral):
    """A USB-C charger/port plus cable, attached at the J1 plug nodes.

    Args:
        name: part name.
        vbus, gnd: plug-side nodes (``board.ext("J1", "VBUS")`` / ``"GND"``).
        cc: plug-side CC node the cable's CC wire lands on (orientation).
        v: open-circuit source voltage (V).
        advert: ``"default"`` (500 mA), ``"1.5A"`` or ``"3.0A"`` - picks Rp.
        rp_rail: 5.0 or 3.3 (Rp pulled to that rail, Table 4-24).
        r_source: cable + source output resistance (ohm).
        i_limit: source current limit (A) or None (ideal Thevenin). A smooth
            ``i_limit*tanh`` fold so Newton stays continuous.
        mode: ``"on"`` VBUS present from t=0 (DC work), ``"attach"`` VBUS off
            until the source sees Rd on CC for ``t_debounce``, then ramps.
        t_rise: VBUS 0 -> v ramp time once enabled.
    """

    nonlinear = True
    branches = 1

    def __init__(self, name: str, vbus: str, gnd: str, cc: str | None = None,
                 v: float = USB_C_SOURCE["V_nom"], advert: str = "1.5A",
                 rp_rail: float = 5.0, r_source: float = USB_C_SOURCE["cable_R"],
                 i_limit: float | None = None, mode: str = "on",
                 t_debounce: float = 0.0, t_rise: float = USB_C_SOURCE["vbus_rise"]):
        nodes = (vbus, gnd) + ((cc,) if cc else ())
        super().__init__(name, nodes)
        self.int = f"{name}.int"
        self.internal = (self.int,)
        if advert not in ADVERTISED_A:
            raise ValueError(f"advert must be one of {list(ADVERTISED_A)}")
        table = USB_C_SOURCE["Rp_5V"] if rp_rail >= 4.0 else USB_C_SOURCE["Rp_3V3"]
        self.v_set, self.advert, self.rp_rail, self.rp = v, advert, rp_rail, table[advert]
        self.r_source = max(float(r_source), 1e-4)
        self.i_limit = i_limit
        self.mode, self.t_debounce, self.t_rise = mode, t_debounce, max(t_rise, 1e-9)
        self.t_on: float | None = 0.0 if mode == "on" else None
        self._t_seen: float | None = None      # first time Rd was seen
        self.cc_state = "unknown"
        self.v_cc = 0.0

    # ---- waveform ----------------------------------------------------------
    @property
    def i_rated(self) -> float:
        """Current the source advertises (A)."""
        return ADVERTISED_A[self.advert]

    def v_open(self, t: float) -> float:
        """Open-circuit VBUS at time t."""
        if self.t_on is None or t < self.t_on:
            return 0.0
        if self.mode == "on":
            return self.v_set
        return self.v_set * min(1.0, (t - self.t_on) / self.t_rise)

    def _iv(self, vd: float) -> tuple[float, float]:
        """Current int->vbus and its derivative for a drop ``vd`` over the source R."""
        g = 1.0 / self.r_source
        if self.i_limit is None:
            return vd * g, g
        x = vd * g / self.i_limit
        th = math.tanh(x)
        return self.i_limit * th, g * (1.0 - th * th)

    def stamp(self, ctx) -> None:
        vbus, gnd = self.nodes[0], self.nodes[1]
        ctx.add_vsource(self.int, gnd, self.v_open(ctx.t), branch=0)
        vd = ctx.vd(self.int, vbus)
        i, g = self._iv(vd)
        ctx.add_conductance(self.int, vbus, g)
        ctx.add_current(self.int, vbus, i - g * vd)
        if len(self.nodes) > 2:                       # Rp Norton from the rail to CC
            cc = self.nodes[2]
            ctx.add_conductance(cc, gnd, 1.0 / self.rp)
            ctx.add_current(gnd, cc, self.rp_rail / self.rp * ctx.srcfact)

    # ---- behaviour: Rd detection -> VBUS on ---------------------------------
    def source_sees(self, v_cc: float) -> str:
        """Source-side CC detection (Table 4-27): ``"Rd"``, ``"Ra"`` or ``"open"``."""
        if v_cc < USB_C_SOURCE["vRa_max"][self.advert]:
            return "Ra"
        if v_cc < USB_C_SOURCE["vOpen_min"][self.advert]:
            return "Rd"
        return "open"

    def sample(self, t: float, sol) -> float | None:
        if len(self.nodes) < 3:
            if self.t_on is None:
                self.t_on = t
            return None
        self.v_cc = sol.vd(self.nodes[2], self.nodes[1])
        self.cc_state = self.source_sees(self.v_cc)
        if self.t_on is not None:
            return None
        if self.cc_state == "Rd":
            if self._t_seen is None:
                self._t_seen = t
            t_go = self._t_seen + self.t_debounce
            if t >= t_go - 1e-15:
                self.t_on = t
                return t + self.t_rise
            return t_go
        self._t_seen = None
        return None

    def update(self, t: float) -> bool:
        if self.t_on is not None and abs(t - self.t_on) < 1e-15 and self.mode == "attach":
            self.circuit.note(t, f"{self.name}: Rd seen on CC ({self.v_cc:.2f} V), VBUS on")
            return True
        return False

    def next_breakpoint(self, t: float) -> float | None:
        if self.t_on is not None and self.mode == "attach" and t < self.t_on + self.t_rise:
            return self.t_on + self.t_rise if t >= self.t_on else self.t_on
        return None

    # ---- results -------------------------------------------------------------
    def current(self, sol) -> float:
        """Current delivered out of VBUS (A, positive when sourcing)."""
        return -sol.i(self, 0)

    def currents(self, sol):
        i = self.current(sol)
        out = [-i, i]
        if len(self.nodes) > 2:
            v = sol.vd(self.nodes[2], self.nodes[1])
            icc = (v - self.rp_rail) / self.rp
            out = [-i, i - icc, icc]
        return out

    def sink_reads(self, sol) -> str:
        """What a sink reads from this source's Rp across its Rd (``classify_cc``)."""
        if len(self.nodes) < 3:
            return "open"
        return classify_cc(sol.vd(self.nodes[2], self.nodes[1]))

    def report(self, sol):
        out = super().report(sol)
        out.update(I_out=self.current(sol), advert=self.advert, i_rated=self.i_rated,
                   sink_reads=self.sink_reads(sol), vbus_on=self.t_on is not None)
        return out


# ---------------------------------------------------------------------------
# MCP1826S LDO
# ---------------------------------------------------------------------------
class Mcp1826(Behavioral):
    """MCP1826S fixed 3.3 V LDO (3-pin SOT-223, no SHDN/PWRGD).

    Electrical model (current from VI to VO through the pass device)::

        e      = Vref(t) - VO
        i_req  = V(ea) + I_sat * tanh(Gp e / I_sat)        (integral + proportional)
        ea:      tau dV/dt + V = I_sat * tanh(G e / I_sat) (1 ohm, so V(ea) is in A)
        i_pass = max0( min( i_req, (VI-VO)/R_on, I_limit ) )
        i_gnd  = Iq * tanh(VI / 0.5 V)                      (VI -> GND)

    ``G`` = 1/R_out from the load-regulation spec (DC accuracy), ``Gp`` the
    high-frequency transconductance (sets load-step droop ~ dI/Gp and the
    crossover Gp/(2 pi C_out)), ``R_on`` from dropout at 1 A. The ea node is
    integrated with backward Euler always (L-stable). ``loop_damping(c_out)``
    gives the small-signal natural frequency and damping of this loop.
    The model is not a stability analysis: the datasheet output-cap rule is
    checked separately by :func:`output_cap_check`.

    Vref ramps 0 -> VOUT over ``t_ss`` once VI rises above ``v_uvlo``;
    it drops to 0 when VI falls below ``v_uvlo - hyst`` or Tj > T_shutdown
    (resumes below T_shutdown - hysteresis).

    Thermal: ``C_th dTj/dt = P - (Tj - T_amb)/theta_JA`` (exact exponential update).
    """

    nonlinear = True
    EPS_I = 2e-6        # A, smoothing width for the current clamps

    def __init__(self, name: str, vi: str, gnd: str, vo: str, p: dict | None = None,
                 t_amb: float = 25.0, theta_ja: float | None = None,
                 tau_ea: float = 10e-6, f_c: float = 300e3, c_ref: float = 10e-6,
                 c_th: float = 0.05, v_uvlo: float | None = None,
                 vout: float | None = None, i_limit: float | None = None):
        super().__init__(name, (vi, gnd, vo))
        p = dict(p or params.MCP1826S)
        self.p = p
        self.vout = float(vout if vout is not None else p["VOUT_nom"])
        self.r_out = p["load_reg"] * self.vout / p["I_out_max"]   # ohm, 0.5 % over 1 A
        self.G = 1.0 / self.r_out
        self.r_on = p["V_dropout_typ"] / p["I_out_max"]           # ohm, PMOS at dropout
        self.i_limit = float(i_limit if i_limit is not None else p["I_limit_typ"])
        self.i_ea = 1.5 * self.i_limit                            # error-amp swing (A-equivalent)
        self.iq = p["I_q_typ"]
        self.t_ss = p["t_startup"]                                 # s, soft-start ramp
        self.v_uvlo = float(v_uvlo if v_uvlo is not None else p["VIN_range"][0])  # [est] no UVLO spec
        self.uvlo_hyst = 0.1                                       # V [est]
        self.tau_ea = tau_ea                                       # s, integrator pole [est]
        # HF transconductance: crossover f_c with the datasheet's 10 uF test cap [est]
        self.Gp = 2 * math.pi * f_c * c_ref
        self.theta_ja = float(theta_ja if theta_ja is not None else p["theta_JA"])
        self.c_th = c_th                                           # J/K, SOT-223 + pad [est]
        self.t_amb = t_amb
        self.tj = t_amb
        self.ea = f"{name}.ea"
        self.internal = (self.ea,)
        self.t_on: float | None = None
        self.uvlo = True
        self.shutdown = False
        self._changed = False
        self.p_diss = 0.0
        self.tj_max_seen = t_amb

    # ---- reference -----------------------------------------------------------
    def vref(self, t: float, mode: str) -> float:
        """Reference (target output) at time t."""
        if self.shutdown:
            return 0.0
        if mode == "dc":
            return 0.0 if self._dc_uvlo else self.vout
        if self.t_on is None:
            return 0.0
        return self.vout * min(1.0, max(0.0, (t - self.t_on) / self.t_ss))

    _dc_uvlo = False    # set per DC iterate from VI (see stamp)

    # ---- device equations ------------------------------------------------------
    def i_pass(self, v_ea: float, vi: float, vo: float, vr: float) -> float:
        """Pass-device current VI -> VO (A) for reference ``vr``."""
        e = self.EPS_I
        req = v_ea + self.i_ea * math.tanh(self.Gp * (vr - vo) / self.i_ea)
        i = smin(req, (vi - vo) / self.r_on, e)
        i = smin(i, self.i_limit, e)
        return smax0(i, e)

    def i_gnd(self, vi: float) -> float:
        """Ground (quiescent) current VI -> GND (A)."""
        return self.iq * math.tanh(max(vi, 0.0) / 0.5)

    def stamp(self, ctx) -> None:
        vi_n, gnd, vo_n = self.nodes
        ea = self.ea
        vi, vo, vg, v_ea = ctx.v(vi_n), ctx.v(vo_n), ctx.v(gnd), ctx.v(ea)
        if ctx.mode == "dc":
            self._dc_uvlo = (vi - vg) < self.v_uvlo
        vr = self.vref(ctx.t, ctx.mode) * ctx.srcfact
        # error amplifier: current into ea = f(VO), 1 S to gnd, C_ea (BE) to gnd
        x = self.G * (vr - (vo - vg)) / self.i_ea
        th = math.tanh(x)
        f0 = self.i_ea * th
        dfdvo = -self.G * (1.0 - th * th)
        ctx.add_current(gnd, ea, f0 - dfdvo * (vo - vg))
        ctx.add_vccs(gnd, ea, vo_n, gnd, dfdvo)
        ctx.add_conductance(ea, gnd, 1.0)
        if ctx.mode != "dc" and ctx.dt > 0:
            gc = self.tau_ea / ctx.dt
            ctx.add_conductance(ea, gnd, gc)
            v_prev = ctx.v_prev(ea) - ctx.v_prev(gnd) if ctx.prev is not None else 0.0
            ctx.add_current(gnd, ea, gc * v_prev)
        # pass device (numerical partials of a smooth function)
        h = 1e-7
        a, b_, c = v_ea - vg, vi - vg, vo - vg
        ip = lambda a_, b2, c_: self.i_pass(a_, b2, c_, vr)   # noqa: E731
        i0 = ip(a, b_, c)
        g_ea = (ip(a + h, b_, c) - ip(a - h, b_, c)) / (2 * h)
        g_vi = (ip(a, b_ + h, c) - ip(a, b_ - h, c)) / (2 * h)
        g_vo = (ip(a, b_, c + h) - ip(a, b_, c - h)) / (2 * h)
        ctx.add_current(vi_n, vo_n, i0 - g_ea * a - g_vi * b_ - g_vo * c)
        ctx.add_vccs(vi_n, vo_n, ea, gnd, g_ea)
        ctx.add_vccs(vi_n, vo_n, vi_n, gnd, g_vi)
        ctx.add_vccs(vi_n, vo_n, vo_n, gnd, g_vo)
        # ground current
        iq0 = self.i_gnd(b_)
        gq = (self.i_gnd(b_ + h) - self.i_gnd(b_ - h)) / (2 * h)
        ctx.add_conductance(vi_n, gnd, gq)
        ctx.add_current(vi_n, gnd, iq0 - gq * b_)

    # ---- state -------------------------------------------------------------------
    def init(self, sol, uic: bool) -> None:
        self.tj = self.tj_max_seen = self.t_amb
        self.shutdown = False
        if uic or sol is None:
            self.t_on, self.uvlo = None, True
        else:
            on = sol.vd(self.nodes[0], self.nodes[1]) >= self.v_uvlo
            self.t_on, self.uvlo = (-1.0, False) if on else (None, True)

    def _ipass_sol(self, sol) -> float:
        g = self.nodes[1]
        return self.i_pass(sol.vd(self.ea, g), sol.vd(self.nodes[0], g),
                           sol.vd(self.nodes[2], g), self.vref(sol.t, sol.mode))

    def accept(self, sol) -> None:
        vi, vo = sol.vd(self.nodes[0], self.nodes[1]), sol.vd(self.nodes[2], self.nodes[1])
        ip = self._ipass_sol(sol)
        self.p_diss = max(vi - vo, 0.0) * ip + vi * self.i_gnd(vi)
        if sol.mode == "dc" or sol.dt <= 0:
            return
        t_ss = self.t_amb + self.p_diss * self.theta_ja
        tau = self.theta_ja * self.c_th
        self.tj = t_ss + (self.tj - t_ss) * math.exp(-sol.dt / tau)
        self.tj_max_seen = max(self.tj_max_seen, self.tj)

    def sample(self, t: float, sol) -> float | None:
        vi = sol.vd(self.nodes[0], self.nodes[1])
        if self.uvlo and vi >= self.v_uvlo:
            self.uvlo, self.t_on, self._changed = False, t, True
            self._note(t, f"VIN {vi:.2f} V >= UVLO, soft start")
            return t + self.t_ss
        if not self.uvlo and vi < self.v_uvlo - self.uvlo_hyst:
            self.uvlo, self.t_on, self._changed = True, None, True
            self._note(t, f"VIN {vi:.2f} V < UVLO, output off")
        if not self.shutdown and self.tj > self.p["T_shutdown"]:
            self.shutdown, self._changed = True, True
            self._note(t, f"thermal shutdown at Tj={self.tj:.1f} C")
        elif self.shutdown and self.tj < self.p["T_shutdown"] - self.p["T_shutdown_hyst"]:
            self.shutdown, self._changed = False, True
            self.t_on = t
            self._note(t, f"thermal restart at Tj={self.tj:.1f} C")
        return None

    def update(self, t: float) -> bool:
        ch, self._changed = self._changed, False
        return ch

    def next_breakpoint(self, t: float) -> float | None:
        if self.t_on is not None and t < self.t_on + self.t_ss:
            return self.t_on + self.t_ss
        return None

    def max_dt(self, t: float) -> float | None:
        if self.t_on is not None and t < self.t_on + self.t_ss:
            return self.t_ss / 50.0
        return None

    def _note(self, t, text):
        circ = getattr(self, "circuit", None)
        if circ is not None:
            circ.note(t, f"{self.name}: {text}")

    # ---- results / analysis ----------------------------------------------------------
    def currents(self, sol):
        g = self.nodes[1]
        vi = sol.vd(self.nodes[0], g)
        ip, iq = self._ipass_sol(sol), self.i_gnd(vi)
        return [ip + iq, -iq, -ip]

    def dropout(self, i_load: float, worst: bool = False) -> float:
        """Dropout voltage (V) at ``i_load``: resistive PMOS, 250 mV typ / 400 mV max at 1 A."""
        v = self.p["V_dropout_max" if worst else "V_dropout_typ"]
        return v * abs(i_load) / self.p["I_out_max"]

    def junction_temp(self, p_diss: float, t_amb: float | None = None) -> float:
        """Steady-state Tj = T_amb + P * theta_JA."""
        return (self.t_amb if t_amb is None else t_amb) + p_diss * self.theta_ja

    def loop_damping(self, c_out: float) -> tuple[float, float]:
        """(natural frequency Hz, damping ratio) of the model loop with ``c_out``.

        Linearised: tau C s^2 + (C + Gp tau) s + (G + Gp) = 0.
        """
        k = self.G + self.Gp
        wn = math.sqrt(k / (self.tau_ea * c_out))
        zeta = (c_out + self.Gp * self.tau_ea) / (2 * math.sqrt(self.tau_ea * c_out * k))
        return wn / (2 * math.pi), zeta

    def report(self, sol):
        out = super().report(sol)
        g = self.nodes[1]
        vi, vo = sol.vd(self.nodes[0], g), sol.vd(self.nodes[2], g)
        ip = self._ipass_sol(sol)
        p_diss = max(vi - vo, 0.0) * ip + vi * self.i_gnd(vi)
        out.update(VIN=vi, VOUT=vo, I_out=ip, P_diss=p_diss,
                   Tj_steady=self.junction_temp(p_diss), Tj=self.tj,
                   headroom=vi - vo - self.dropout(ip, worst=True),
                   in_dropout=ip > 1e-4 and (vi - vo) < self.dropout(ip, worst=True) * 1.05,
                   current_limited=ip > 0.98 * self.i_limit, shutdown=self.shutdown)
        return out


class RailLoad(Part):
    """Supply-current sink standing in for a chip's power pin.

    Draws ``i(t)`` (float or waveform from ``sim.parts.passive``) from ``a``
    to ``b`` once the rail is up, and behaves like a resistor below
    ``v_knee`` (``i * tanh(V / v_knee)``), so an unpowered rail is not
    pulled negative. Used by the power scenarios for chips without a model.
    """

    nonlinear = True

    def __init__(self, name: str, a: str, b: str, i, v_knee: float = 0.5):
        super().__init__(name, (a, b))
        self.i, self.v_knee = i, v_knee

    def level(self, t: float) -> float:
        return self.i(t) if callable(self.i) else float(self.i)

    def iv(self, v: float, t: float) -> tuple[float, float]:
        """(current, dI/dV) at voltage v."""
        if v <= 0.0:
            return 0.0, self.level(t) / self.v_knee
        th = math.tanh(v / self.v_knee)
        i0 = self.level(t)
        return i0 * th, i0 * (1.0 - th * th) / self.v_knee

    def stamp(self, ctx) -> None:
        v = ctx.vd(*self.nodes)
        i, g = self.iv(v, ctx.t)
        i *= ctx.srcfact
        g = max(g * ctx.srcfact, 1e-12)
        ctx.add_conductance(*self.nodes, g)
        ctx.add_current(*self.nodes, i - g * v)

    def next_breakpoint(self, t: float) -> float | None:
        for tb in getattr(self.i, "breakpoints", None) or ():
            if tb > t:
                return tb
        return None

    def currents(self, sol):
        i = self.iv(sol.vd(*self.nodes), sol.t)[0]
        return [i, -i]


def output_cap_check(c_out: float, esr: float = 0.0, p: dict | None = None) -> tuple[bool, str]:
    """MCP1826 output capacitor rule: >= 1 uF ceramic, ESR in 0..2 ohm (DS22057 sec 4.x)."""
    p = p or params.MCP1826S
    lo, hi = p["ESR_out_range"]
    ok = c_out >= p["C_out_min"] and lo <= esr <= hi
    return ok, (f"C_out {c_out * 1e6:.1f} uF (min {p['C_out_min'] * 1e6:.1f} uF), "
                f"ESR {esr * 1e3:.0f} mohm (allowed {lo:g}-{hi:g} ohm)")


# ---------------------------------------------------------------------------
# Factories (+ registry)
# ---------------------------------------------------------------------------
def usb_c_source(name: str, vbus: str, gnd: str, cc: str | None = None, **kw) -> UsbCSource:
    """Factory alias for :class:`UsbCSource`."""
    return UsbCSource(name, vbus, gnd, cc, **kw)


def ldo_mcp1826(name: str, vi: str, gnd: str, vo: str, **kw) -> Mcp1826:
    """Factory alias for :class:`Mcp1826`."""
    return Mcp1826(name, vi, gnd, vo, **kw)


def _register() -> None:
    from sim.registry import register

    @register(name="ldo_mcp1826", mpn="MCP1826S", priority=10)
    def _make(b):
        """U4: pins VI / GND / VO by name (SOT-223 tab is GND)."""
        return Mcp1826(b.ref, b.node_named("VI"), b.node_named("GND"), b.node_named("VO"),
                       p=b.params or params.MCP1826S)


_register()

__all__ = ["UsbCSource", "Mcp1826", "RailLoad", "usb_c_source", "ldo_mcp1826", "output_cap_check",
           "classify_cc", "USB_C_SOURCE", "ADVERTISED_A", "smin", "smax0"]
