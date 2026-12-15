"""Power-up scenario: plug a USB-C charger in and bring the rails up.

Timeline (transient from 0 V, ``uic=True``)::

    0           cable attached: the source sees the 5.1k Rd on CC1
    t_on        after the (shortened) tCCDebounce: VBUS ramps 0 -> 5 V in t_rise
                -> J1 -> F1 -> +5V; U4 starts above its UVLO, 100 us soft start
                -> +3V3; RP2040 RUN follows +3V3 through its internal pull-up
    t_full      3.3 V loads step boot -> max (252 MHz core, SD, PSRAM, hub HS, HDMI)
    t_p1, t_p2  500 mA devices plugged into J8 then J9
    t_rel       every load drops back to the boot level

Chips are stood in by :class:`sim.parts.power.RailLoad` sinks from the
``budget.LOADS`` table, so currents match the chip datasheet numbers.

    py -3.12 -m sim.scenarios.power_up
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

import numpy as np

from sim import params
from sim.board_sim import BoardSim
from sim.parts.passive import Capacitor, PTCFuse, Resistor, pwl
from sim.parts.power import Mcp1826, output_cap_check
from sim.scenarios.budget import (CHIP_REFS, LOADS, Check, add_source, attach_loads,
                                  build_power_board)

#: Copper for the transient (GND kept ideal so a run takes seconds, not minutes).
TRAN_NETS = frozenset({"+5V", "+3V3", "Net-(F1-Pad1)", "/VBUS1", "/VBUS2"})
RISE = 1e-6          # s, load-step edge [est: core clock switch / card wake-up]


@dataclass
class Timeline:
    """Event times of the run (s)."""
    t_debounce: float = 0.1e-3     # spec tCCDebounce is 100-200 ms; shortened (nothing happens)
    t_rise: float = 1.0e-3         # VBUS ramp
    t_full: float = 1.8e-3
    t_p1: float = 2.2e-3
    t_p2: float = 2.6e-3
    t_rel: float = 3.0e-3
    t_stop: float = 3.4e-3


def _wave(ld, tl: Timeline):
    """Load current waveform for one LOADS entry."""
    boot, full = ld.boot, ld.max
    if ld.ref == "J8":
        t0 = tl.t_p1
    elif ld.ref == "J9":
        t0 = tl.t_p2
    else:
        t0 = tl.t_full
    return pwl([(0.0, boot), (t0, boot), (t0 + RISE, full), (tl.t_rel, full),
                (tl.t_rel + RISE, boot)])


def simulate(board: BoardSim | None = None, tl: Timeline | None = None, advert: str = "1.5A",
             v_src: float = 5.0, dt_max: float = 10e-6):
    """Build (if needed) and run the power-up transient.

    Returns ``(board, result, timeline, source)``.
    """
    tl = tl or Timeline()
    b = board or build_power_board(copper=TRAN_NETS)
    src = add_source(b, advert=advert, v=v_src, mode="attach", t_debounce=tl.t_debounce,
                     t_rise=tl.t_rise)
    attach_loads(b, lambda ld: _wave(ld, tl))
    if "U1" in b.board.components and "U1" not in b.mapped:
        # RP2040 RUN: internal pull-up to IOVDD (RP2040 DS 2.13, params RUN_pullup) + pad C.
        b.add(Resistor("U1.RUN_pu", b.node("U1", "22"), b.node("U1", "26"),
                       params.RP2040["pull_typ_R"]))
        b.add(Capacitor("U1.RUN_c", b.node("U1", "26"), "GND", params.RP2040["pin_cap"]))
    res = b.circuit.transient(tl.t_stop, 1e-6, uic=True, dt_max=dt_max)
    return b, res, tl, src


def _cross(t, v, level, after=0.0):
    """First time v rises through ``level`` after ``after`` (linear interpolation)."""
    idx = np.nonzero((v >= level) & (t >= after))[0]
    if not len(idx):
        return None
    k = idx[0]
    if k == 0:
        return float(t[0])
    return float(t[k - 1] + (level - v[k - 1]) * (t[k] - t[k - 1]) / (v[k] - v[k - 1]))


def _window(t, a, b_):
    return (t >= a) & (t <= b_)


def evaluate(b: BoardSim, res, tl: Timeline, src) -> list[Check]:
    """Turn the transient into pass/fail checks."""
    rp, mp, usb_a = params.RP2040, params.MCP1826S, params.USB_A_RECEPTACLE
    t = res.t
    checks: list[Check] = []
    ldo: Mcp1826 = b.circuit["U4"]

    # --- attach + VBUS -----------------------------------------------------------
    sink = src.sink_reads(res.final)
    checks.append(Check("source detects Rd and enables VBUS",
                        None if src.t_on is None else src.t_on, "Rd 5.1k on CC",
                        src.t_on is not None, f"CC1 {src.v_cc:.3f} V, sink reads '{sink}'"))
    checks.append(Check("sink reads the advertised current from CC", sink, src.advert,
                        sink == src.advert, "Type-C Table 4-36 vRd windows"))
    if src.t_on is None:
        return checks
    v5 = res.v(b.node("U4", "1"))
    v3 = res.v("+3V3")
    i_src = -res.i(src)
    t_on, t_up = src.t_on, src.t_on + tl.t_rise

    # --- inrush ----------------------------------------------------------------------
    w = _window(t, t_on, tl.t_full)
    i_pk = float(i_src[w].max())
    f1: PTCFuse = b.circuit["F1"]
    checks.append(Check("inrush peak current vs F1 I_trip", i_pk, f1.i_trip, i_pk < f1.i_trip,
                        f"VBUS rise {tl.t_rise * 1e3:g} ms + U4 soft start {ldo.t_ss * 1e6:g} us"))
    caps = [p for p in b.circuit.parts.values() if isinstance(p, Capacitor)]
    sol_f = res.at(tl.t_full)
    q = sum(c.c * max(sol_f.vd(*c.nodes), 0.0) for c in caps)
    lim_q = usb_a["C_device_max"] * 5.0
    checks.append(Check("inrush charge into board caps (C*V) vs USB 2.0 10 uF x 5 V", q, lim_q,
                        q <= lim_q, f"= {q / 5.0 * 1e6:.1f} uF equivalent at 5 V; "
                        "USB 2.0 sec 7.2.4.1 limit (compliance; chargers tolerate more)"))

    # --- +3V3 ramp + RUN ---------------------------------------------------------------
    t10 = _cross(t, v3, 0.1 * ldo.vout, t_on)
    t90 = _cross(t, v3, 0.9 * ldo.vout, t_on)
    t_ok = _cross(t, v3, rp["USB_VDD_min"], t_on)
    checks.append(Check("+3V3 reaches USB_VDD_min after VBUS on", None if t_ok is None else
                        t_ok - t_on, 10e-3, t_ok is not None and t_ok - t_on <= 10e-3,
                        f"10-90 % rise {((t90 or 0) - (t10 or 0)) * 1e6:.0f} us"))
    w = _window(t, t_on, tl.t_full)
    over = float(v3[w].max())
    checks.append(Check("+3V3 start-up overshoot", over, mp["VOUT_nom"] * (1 + mp["VOUT_tol"]),
                        over <= mp["VOUT_nom"] * (1 + mp["VOUT_tol"])))
    dips = np.maximum.accumulate(v3[w]) - v3[w]
    checks.append(Check("+3V3 ramp monotonic (largest dip)", float(dips.max()), 0.05,
                        float(dips.max()) <= 0.05))
    if "U1" in b.board.components:
        vrun = res.v(b.node("U1", "26"))
        t_run = _cross(t, vrun, rp["RUN_VIH"], t_on)
        checks.append(Check("RP2040 RUN released (V > VIH)", None if t_run is None else
                            t_run - t_on, 10e-3, t_run is not None,
                            "internal pull-up only, no RUN RC on the board; POR on DVDD"))
        if t_run is not None:
            after = t >= t_run
            vmin = float(vrun[after].min())
            checks.append(Check("RUN stays high after release (no reset glitch)", vmin,
                                rp["RUN_VIL"], vmin > rp["RUN_VIL"],
                                "includes the load steps"))

    # --- load steps --------------------------------------------------------------------
    pads = [b.node("U1", p) for p in ("1", "10", "22", "33", "42", "48", "49")]
    w = _window(t, tl.t_full, tl.t_stop)
    v3min = min(float(res.v(n)[w].min()) for n in pads)
    checks.append(Check("+3V3 min at RP2040 pads during load steps", v3min, rp["USB_VDD_min"],
                        v3min >= rp["USB_VDD_min"], "step boot -> max load in 1 us"))
    w_rel = _window(t, tl.t_rel, tl.t_stop)
    v3max = float(v3[w_rel].max())
    checks.append(Check("+3V3 overshoot on load release", v3max,
                        mp["VOUT_nom"] * (1 + mp["VOUT_tol"]),
                        v3max <= mp["VOUT_nom"] * (1 + mp["VOUT_tol"])))
    head = v5 - v3 - np.array([ldo.dropout(i, worst=True) for i in -res.current("U4", 2)])
    hmin = float(head[w].min())
    checks.append(Check("U4 headroom during load steps (VIN-VOUT-Vdrop_max)", hmin, 0.0,
                        hmin >= 0.0, f"+5V at U4 min {float(v5[w].min()):.3f} V"))
    vj8 = res.vd(b.ext("J8", "VBUS"), b.ext("J8", "GND"))
    k0 = np.searchsorted(t, tl.t_p2) - 1
    w2 = _window(t, tl.t_p2, tl.t_rel)
    droop = float(vj8[k0] - vj8[w2].min())
    checks.append(Check("J8 VBUS droop when J9 device plugged", droop, 0.330, droop <= 0.330,
                        "USB 2.0 sec 7.2.4.2 droop limit 330 mV"))
    for ref in ("F1", "F2", "F3"):
        f = b.circuit[ref]
        checks.append(Check(f"{ref} not tripped during power-up", f.temp, f.t_switch,
                            not f.tripped, f"PTC temperature at end {f.temp:.1f} C"))
    ipk3 = float(np.max(-res.current("U4", 2)))
    checks.append(Check("U4 never in current limit", ipk3, ldo.i_limit, ipk3 < 0.98 * ldo.i_limit))

    # --- output capacitor rule (datasheet) + loop note ---------------------------------
    c_out = sum(c.c for c in caps if c.nodes[0] == "+3V3" or c.nodes[0].startswith("+3V3@"))
    ok, note = output_cap_check(c_out, params.MLCC["ESR"])
    fn, zeta = ldo.loop_damping(c_out)
    checks.append(Check("U4 output capacitance / ESR (stability rule)", c_out, mp["C_out_min"],
                        ok, f"{note}; model loop f_n {fn / 1e3:.0f} kHz, zeta {zeta:.2f}"))
    return checks


def run(board: BoardSim | None = None, tl: Timeline | None = None, **kw) -> list[Check]:
    """Power-up checks. ``board``: a fresh :func:`budget.build_power_board` board or None."""
    b, res, tl, src = simulate(board, tl, **kw)
    return evaluate(b, res, tl, src)


def main(argv=None) -> int:
    import time
    t0 = time.time()
    b, res, tl, src = simulate()
    checks = evaluate(b, res, tl, src)
    for c in checks:
        print(c)
    print(f"{sum(c.passed for c in checks)}/{len(checks)} passed; {len(res.t)} points, "
          f"{time.time() - t0:.1f} s")
    for te, text in res.events:
        print(f"  {te * 1e3:8.4f} ms  {text}")
    return 0


__all__ = ["run", "simulate", "evaluate", "Timeline", "CHIP_REFS", "LOADS"]

if __name__ == "__main__":
    sys.exit(main())
