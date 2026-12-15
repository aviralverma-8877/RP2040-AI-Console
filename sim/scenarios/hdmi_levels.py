"""HDMI DC levels: RP2040 GPIO6-13 through the 270 ohm resistors into a TMDS sink.

PicoDVI drives each TMDS line single-ended from a GPIO through a series
resistor (R7-R14, 270 ohm) and the TV terminates every line with 50 ohm to
AVcc = 3.3 V (``params.HDMI_A``). A line driven high sits at ~AVcc (no
current); a line driven low pulls V = AVcc * Rs / (Rs + 50) with
Rs = 270 + R_out(low) + copper.

The scenario solves the real board (copper on the GPIO and TMDS nets, J2
contacts, an :class:`~sim.chips.periph.HdmiSink` on J2's external nodes) for
both polarities of every lane, and reports per lane:

* single-ended swing ``V_high - V_low`` of each line,
* differential level ``V_P - V_N`` (both states) and its peak-to-peak value,
* common mode ``(V_P + V_N) / 2``,
* the current each GPIO sinks and the total IOVSS current (4 lines low).

Windows: HDMI 1.4 sink single-ended swing 150-1200 mV, common mode
``Vicm_range`` (``params.HDMI_A``, [verify]); PicoDVI-style reference window
350-600 mV swing [est: 270 ohm / 12 mA builds reported working on common TVs].
Intra-pair and inter-pair skew come from ``sim/data/pcb_nets.json``
``diff_pairs.tmds_lanes`` (GPIO side + TMDS side lengths), against HDMI 1.4
source budgets at 252 Mb/s: intra-pair 0.15 Tbit, inter-pair 0.20 Tchar.

Run: ``py -3.12 -m sim.scenarios.hdmi_levels``.
"""

from __future__ import annotations

import sys

from sim import params
from sim.board_sim import build_board
from sim.chips.periph import HdmiSink
from sim.nets import load_pcb_nets
from sim.parts.digital import Pin

RP, H = params.RP2040, params.HDMI_A

#: Lane -> (P GPIO, N GPIO); project.md: 6=CK-, 7=CK+, 8=D0-, 9=D0+, ...
LANES = {"CK": (7, 6), "D0": (9, 8), "D1": (11, 10), "D2": (13, 12)}
#: RP2040 QFN-56 pad of each GPIO (RP2040 datasheet sec 1.4 pinout) [DS].
GPIO_PAD = {6: "8", 7: "9", 8: "11", 9: "12", 10: "13", 11: "14", 12: "15", 13: "16"}
#: PicoDVI-style reference swing window (mV) [est].
PICODVI_SWING_MV = (350.0, 600.0)
#: TMDS bit time at 640x480 (25.2 MHz pixel clock x 10) [DS: PicoDVI README].
T_BIT = 1.0 / (10 * 25.2e6)
SKEW_INTRA_MAX = 0.15 * T_BIT          # HDMI 1.4 source intra-pair skew [DS]
SKEW_INTER_MAX = 0.20 * 10 * T_BIT     # HDMI 1.4 source inter-pair skew [DS]

TMDS_NETS = {"Net-(U1-GPIO6)", "Net-(U1-GPIO7)", "Net-(U1-GPIO8)", "Net-(U1-GPIO9)",
             "Net-(U1-GPIO10)", "Net-(U1-GPIO11)", "Net-(U1-GPIO12)", "Net-(U1-GPIO13)",
             "/TMDS_CK_P", "/TMDS_CK_N", "/TMDS_D0_P", "/TMDS_D0_N", "/TMDS_D1_P",
             "/TMDS_D1_N", "/TMDS_D2_P", "/TMDS_D2_N", "+3V3"}


def _chk(name, ok, detail="", warn=False):
    return {"name": name, "status": "PASS" if ok else ("WARN" if warn else "FAIL"),
            "detail": detail}


def analytic_low(drive_mA: int = 12, rs: float = H["series_R_design"],
                 avcc: float = H["sink_AVcc"], rt: float = H["sink_term_R"]) -> float:
    """Hand formula for the low-level line voltage (no copper)."""
    r = rs + RP["rout_low"][drive_mA]
    return avcc * r / (r + rt)


def build(board=None, drive_mA: int = 12, skip=(), copper=None):
    """Board (U1-U6 stubbed out) + 8 GPIO pins + the sink. Returns ``(sim, pins, sink)``."""
    sim = build_board(board, skip={"U1", "U2", "U3", "U4", "U5", "U6", *skip},
                      copper=TMDS_NETS if copper is None else copper)
    sim.tie(sim.node("U4", "3"), 3.3, "LDO_STUB")
    iovdd = sim.node("U1", "10")
    pins = {}
    for g, pad in GPIO_PAD.items():
        pins[g] = sim.add(Pin(f"U1.GPIO{g}", sim.node("U1", pad), vdd=iovdd,
                              r_high=RP["rout_high"][drive_mA], r_low=RP["rout_low"][drive_mA],
                              drive=0))
    lines = {}
    for lane in LANES:
        for pol in "+-":
            lines[f"{lane}{pol}"] = sim.ext("J2", f"{lane}{pol}")
    sink = sim.add(HdmiSink("TV", lines, gnd=sim.ext("J2", "GND")))
    return sim, pins, sink


def _solve(sim, pins, sink, p_high: bool):
    for lane, (gp, gn) in LANES.items():
        pins[gp].drive(1 if p_high else 0)
        pins[gn].drive(0 if p_high else 1)
    op = sim.dc()
    return op, sink.levels(op), {g: p.pin_current(op) for g, p in pins.items()}   # + = sinking


def skew_report(pcb: dict | None = None) -> dict:
    """Per-lane intra-pair skew and inter-pair spread (ps) from ``pcb_nets.json``."""
    pcb = pcb if pcb is not None else load_pcb_nets()
    if not pcb or "diff_pairs" not in pcb:
        return {}
    ps_mm = pcb["meta"].get("ps_per_mm", 5.9)
    lanes = pcb["diff_pairs"]["tmds_lanes"]
    out = {}
    for lane, d in lanes.items():
        lp, ln = d["P"]["len_total_mm"], d["N"]["len_total_mm"]
        out[lane] = {"len_P_mm": lp, "len_N_mm": ln, "skew_mm": abs(lp - ln),
                     "skew_ps": abs(lp - ln) * ps_mm, "vias": d["P"]["vias"] + d["N"]["vias"]}
    means = [0.5 * (v["len_P_mm"] + v["len_N_mm"]) for v in out.values()]
    spread = (max(means) - min(means)) * ps_mm if means else 0.0
    return {"lanes": out, "inter_pair_ps": spread, "ps_per_mm": ps_mm}


def run(board=None, drive_mA: int = 12, verbose=False, copper=None) -> dict:
    """Solve both states, check the windows. Returns the scenario result dict."""
    sim, pins, sink = build(board, drive_mA, copper=copper)
    _, va, ia = _solve(sim, pins, sink, True)
    _, vb, ib = _solve(sim, pins, sink, False)
    lanes, checks = {}, []
    for lane in LANES:
        p, n = f"{lane}+", f"{lane}-"
        sw_p, sw_n = va[p] - vb[p], vb[n] - va[n]
        d_a, d_b = va[p] - va[n], vb[p] - vb[n]
        cm = 0.5 * (va[p] + va[n])
        lanes[lane] = {"V_P_high": va[p], "V_P_low": vb[p], "V_N_high": vb[n], "V_N_low": va[n],
                       "swing_P_mV": sw_p * 1e3, "swing_N_mV": sw_n * 1e3,
                       "vdiff_mV": (d_a * 1e3, d_b * 1e3), "vdiff_pp_mV": (d_a - d_b) * 1e3,
                       "vcm_V": cm}
        lo, hi = H["swing_min_mV"], H["swing_max_mV"]
        sw = min(sw_p, sw_n) * 1e3
        checks.append(_chk(f"{lane}: single-ended swing in {lo:.0f}-{hi:.0f} mV",
                           lo <= sw_p * 1e3 <= hi and lo <= sw_n * 1e3 <= hi,
                           f"P {sw_p * 1e3:.0f} mV, N {sw_n * 1e3:.0f} mV"))
        a, b = PICODVI_SWING_MV
        checks.append(_chk(f"{lane}: swing in PicoDVI reference window {a:.0f}-{b:.0f} mV",
                           a <= sw <= b, f"{sw:.0f} mV", warn=True))
        c0, c1 = H["Vicm_range"]
        checks.append(_chk(f"{lane}: common mode in {c0}-{c1} V", c0 <= cm <= c1, f"{cm:.3f} V"))
    i_low = max(max(ia.values()), max(ib.values()))
    i_tot = sum(i for i in ia.values() if i > 0)
    checks.append(_chk(f"per-GPIO sink current <= {drive_mA} mA drive setting",
                       i_low <= drive_mA * 1e-3, f"{i_low * 1e3:.2f} mA", warn=True))
    checks.append(_chk("total IOVSS current (4 lines low) <= 50 mA", i_tot <= RP["I_IOVSS_total_max"],
                       f"{i_tot * 1e3:.1f} mA"))
    v_formula = analytic_low(drive_mA)
    checks.append(_chk("solver matches hand formula (low level, +/-20 mV)",
                       abs(lanes["D0"]["V_P_low"] - v_formula) < 0.02,
                       f"solver {lanes['D0']['V_P_low']:.4f} V, formula {v_formula:.4f} V"))
    sk = skew_report()
    for lane, d in sk.get("lanes", {}).items():
        checks.append(_chk(f"{lane}: intra-pair skew <= {SKEW_INTRA_MAX * 1e12:.0f} ps",
                           d["skew_ps"] * 1e-12 <= SKEW_INTRA_MAX,
                           f"{d['skew_mm']:.2f} mm = {d['skew_ps']:.1f} ps"))
    if sk:
        checks.append(_chk(f"inter-pair skew <= {SKEW_INTER_MAX * 1e9:.1f} ns",
                           sk["inter_pair_ps"] * 1e-12 <= SKEW_INTER_MAX,
                           f"{sk['inter_pair_ps']:.1f} ps"))
    out = {"scenario": "hdmi_levels", "drive_mA": drive_mA,
           "passed": all(c["status"] != "FAIL" for c in checks), "checks": checks,
           "lanes": lanes, "gpio_current_A": {"P_high": ia, "P_low": ib},
           "skew": sk, "formula_low_V": v_formula}
    if verbose:
        print(format_result(out))
    return out


def drive_sweep(board=None) -> dict:
    """Swing (mV, lane D0) for each RP2040 drive setting (2/4/8/12 mA)."""
    return {mA: run(board, mA, copper=False)["lanes"]["D0"]["swing_P_mV"] for mA in RP["drive_mA"]}


def format_result(res: dict) -> str:
    lines = [f"== {res['scenario']} ({res['drive_mA']} mA): {'PASS' if res['passed'] else 'FAIL'}"]
    for lane, d in res["lanes"].items():
        lines.append(f"  {lane}: high {d['V_P_high']:.3f} V low {d['V_P_low']:.3f} V "
                     f"swing {d['swing_P_mV']:.0f}/{d['swing_N_mV']:.0f} mV "
                     f"Vdiff_pp {d['vdiff_pp_mV']:.0f} mV Vcm {d['vcm_V']:.3f} V")
    for c in res["checks"]:
        lines.append(f"  [{c['status']}] {c['name']}: {c['detail']}")
    return "\n".join(lines)


def main(argv=None) -> int:
    res = run(verbose=True)
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
