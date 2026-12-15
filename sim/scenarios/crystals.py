"""Crystal checks: load capacitance, frequency pulling, oscillation margin, drive level.

Y1 (ABM8-272-T3, 12 MHz, CL 10 pF) on the RP2040 XOSC with C16/C17 (15 pF
each) and R6 (1 k) on XOUT, as in the RP2040 hardware design guide.
Y2 (ABLS-12.000MHZ-B4-T, 12 MHz, CL 18 pF) on the FE1.1s with no load caps
(vendor app circuit; the hub is assumed to have internal load caps).

Formulas:

* Load: ``CL_eff = C1*C2/(C1+C2) + C_stray`` (``params.crystal_load_capacitance``).
* Pulling: ``df/f = Cm/2 * (1/(C0+CL_eff) - 1/(C0+CL_spec))``.
* Pierce negative resistance (small signal, ``Rd`` series resistor on the
  amplifier output): ``|R_neg| = gm / (w^2 Ca Cb) / (1 + (w Cb Rd)^2)`` with Ca,
  Cb the caps plus half the stray each. Margin = ``|R_neg| / ESR_max`` should be
  >= 5 (common crystal vendor guidance, e.g. ST AN2867).
* Drive level: ``P = ESR * (w (C0 + CL) V_rms)^2`` with ~1 V p-p at XIN [est].

The amplifier transconductance and the crystals' motional capacitance are not
in the datasheets we have; they are estimates (``XTAL_EST``) and marked so
in the results.

Run: ``py -3.12 -m sim.scenarios.crystals``.
"""

from __future__ import annotations

import math
import sys

from sim import BOARD_JSON, params
from sim.netlist import load_board
from sim.registry import parse_value

#: Estimates used by the margin and pulling numbers.
XTAL_EST = {
    "gm_rp2040": 5e-3,      # A/V, RP2040 XOSC amplifier [est; not in the RP2040 datasheet]
    "gm_fe11s": 5e-3,       # A/V, FE1.1s oscillator [est]
    "Cm_abm8": 4e-15,       # F, 3.2x2.5 mm 12 MHz AT-cut motional C [est]
    "Cm_hc49": 15e-15,      # F, HC-49/US 12 MHz motional C [est]
    "stray": params.ABM8_272["stray_pF"] * 1e-12,  # F, PCB + pin capacitance [est]
    "fe11s_internal_CL": None,  # F, FE1.1s internal load (unknown: datasheet does not give it) [verify]
    "v_pp_xin": 1.0,        # V, oscillation amplitude at XIN [est]
}
#: USB clock tolerance: FS +/-2500 ppm, HS +/-500 ppm (USB 2.0 sec 7.1.11) [DS].
USB_PPM = {"FS": 2500.0, "HS": 500.0}
MARGIN_MIN = 5.0


def _chk(name, ok, detail="", warn=False):
    return {"name": name, "status": "PASS" if ok else ("WARN" if warn else "FAIL"),
            "detail": detail}


def pulling_ppm(cm: float, c0: float, cl_eff: float, cl_spec: float) -> float:
    """Frequency offset (ppm) at load ``cl_eff`` vs the specified ``cl_spec``."""
    return cm / 2.0 * (1.0 / (c0 + cl_eff) - 1.0 / (c0 + cl_spec)) * 1e6


def negative_resistance(gm: float, f: float, ca: float, cb: float, rd: float = 0.0) -> float:
    """Magnitude of the Pierce negative resistance (ohm)."""
    w = 2 * math.pi * f
    return gm / (w * w * ca * cb) / (1.0 + (w * cb * rd) ** 2)


def drive_level(esr: float, f: float, c0: float, cl: float, v_pp: float) -> float:
    """Crystal dissipation (W) for ``v_pp`` at the crystal pins."""
    i = 2 * math.pi * f * (c0 + cl) * v_pp / (2 * math.sqrt(2))
    return esr * i * i


def _caps_on(board, net: str) -> list[tuple[str, float]]:
    """``[(ref, F)]`` capacitors from ``net`` to GND."""
    out = []
    for ref, pin in board.nets.get(net, []):
        c = board.components[ref]
        if ref.startswith("C") and any(p.net == "GND" for p in c.pins.values()):
            out.append((ref, parse_value(c.value)))
    return out


def check_y1(board) -> tuple[list, dict]:
    p = params.ABM8_272
    xin, xo = board.net_of("Y1", "1"), board.net_of("Y1", "3")
    caps_in, caps_out = _caps_on(board, xin), _caps_on(board, xo)
    c1 = sum(c for _, c in caps_in)
    c2 = sum(c for _, c in caps_out)
    stray = XTAL_EST["stray"]
    checks = [_chk("Y1: load caps on both pins", bool(caps_in and caps_out),
                   f"XIN {caps_in}, XOUT side {caps_out}")]
    rd = 0.0
    for ref, pin in board.nets.get(xo, []):
        if ref.startswith("R"):
            rd = parse_value(board.components[ref].value)
    d = {"C1": c1, "C2": c2, "stray": stray, "Rd": rd}
    if not (c1 and c2):
        return checks, d
    cl = params.crystal_load_capacitance(c1, c2, stray)
    ppm = pulling_ppm(XTAL_EST["Cm_abm8"], p["C0"], cl, p["CL"])
    ca, cb = c1 + stray / 2, c2 + stray / 2
    rneg = negative_resistance(XTAL_EST["gm_rp2040"], p["f"], ca, cb, rd)
    margin = rneg / p["ESR_max"]
    pdrv = drive_level(p["ESR_max"], p["f"], p["C0"], cl, XTAL_EST["v_pp_xin"])
    total = abs(ppm) + p["tol_ppm"] + p["stab_ppm"]
    d.update(CL_eff=cl, pulling_ppm=ppm, R_neg=rneg, margin=margin, drive_W=pdrv,
             total_ppm=total)
    checks += [
        _chk(f"Y1: CL_eff within 2 pF of CL {p['CL'] * 1e12:.0f} pF",
             abs(cl - p["CL"]) <= 2e-12, f"{c1 * 1e12:.0f}/{c2 * 1e12:.0f} pF + "
             f"{stray * 1e12:.0f} pF stray = {cl * 1e12:.2f} pF"),
        _chk("Y1: pulling + tolerance + stability within USB FS +/-2500 ppm",
             total <= USB_PPM["FS"], f"pull {ppm:+.1f} ppm, total {total:.0f} ppm"),
        _chk(f"Y1: negative-resistance margin >= {MARGIN_MIN:.0f}x ESR [est gm]",
             margin >= MARGIN_MIN, f"|R_neg| {rneg:.0f} ohm (Rd {rd:.0f}) vs ESR "
             f"{p['ESR_max']:.0f} ohm = {margin:.1f}x", warn=True),
        _chk("Y1: drive level below max", pdrv <= p["drive_max"],
             f"{pdrv * 1e6:.1f} uW vs {p['drive_max'] * 1e6:.0f} uW [est amplitude]"),
    ]
    return checks, d


def check_y2(board) -> tuple[list, dict]:
    p = params.ABLS_12M_B4
    n1, n2 = board.net_of("Y2", "1"), board.net_of("Y2", "2")
    caps = _caps_on(board, n1) + _caps_on(board, n2)
    stray = XTAL_EST["stray"]
    on_hub = {r for r, _ in board.nets.get(n1, [])} | {r for r, _ in board.nets.get(n2, [])}
    checks = [_chk("Y2: on FE1.1s XIN/XOUT", "U5" in on_hub, f"nets {n1}, {n2}"),
              _chk("Y2: no external load caps (vendor app circuit)", not caps, f"caps {caps}")]
    internal = XTAL_EST["fe11s_internal_CL"]
    cl = (internal or 0.0) + stray if not caps else \
        params.crystal_load_capacitance(caps[0][1], caps[-1][1], stray)
    ppm = pulling_ppm(XTAL_EST["Cm_hc49"], p["C0"], cl, p["CL"])
    total = abs(ppm) + p["tol_ppm"] + p["stab_ppm"]
    c_need = 2 * (p["CL"] - stray)
    ca = cb = (internal or 0.0) * 2 + stray / 2 + p["C0"]    # pins only see stray + internal
    rneg = negative_resistance(XTAL_EST["gm_fe11s"], p["f"], ca, cb)
    d = {"CL_eff": cl, "pulling_ppm": ppm, "total_ppm": total, "caps": caps,
         "caps_needed_each": c_need, "R_neg": rneg, "internal_CL_known": internal is not None}
    checks += [
        _chk("Y2: pulling + tolerance + stability within USB HS +/-500 ppm",
             total <= USB_PPM["HS"],
             f"CL_eff {cl * 1e12:.1f} pF vs spec {p['CL'] * 1e12:.0f} pF -> "
             f"{ppm:+.0f} ppm, total {total:.0f} ppm"
             + ("" if internal is not None else
                " (FE1.1s internal load caps unknown, stray only [est]; external "
                f"{c_need * 1e12:.0f} pF each would centre it)"),
             warn=internal is None),
        _chk("Y2: oscillation margin (very large with no load caps) [est gm]",
             rneg / p["ESR_max"] >= MARGIN_MIN,
             f"|R_neg| ~{rneg:.0f} ohm vs ESR {p['ESR_max']:.0f} ohm", warn=True),
    ]
    return checks, d


def run(board=None, verbose=False) -> dict:
    board = board or load_board(BOARD_JSON)
    c1, d1 = check_y1(board)
    c2, d2 = check_y2(board)
    checks = c1 + c2
    out = {"scenario": "crystals", "passed": all(c["status"] != "FAIL" for c in checks),
           "checks": checks, "Y1": d1, "Y2": d2, "estimates": dict(XTAL_EST)}
    if verbose:
        print(format_result(out))
    return out


def format_result(res: dict) -> str:
    lines = [f"== {res['scenario']}: {'PASS' if res['passed'] else 'FAIL'}"]
    lines += [f"  [{c['status']}] {c['name']}: {c['detail']}" for c in res["checks"]]
    return "\n".join(lines)


def main(argv=None) -> int:
    return 0 if run(verbose=True)["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
