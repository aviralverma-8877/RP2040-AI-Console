"""Power budget scenario: DC operating points of the whole power tree.

USB-C source -> J1 -> F1 -> +5V -> {U4 -> +3V3, F2 -> J8, F3 -> J9, HDMI +5V}.
Chip supply currents come from ``sim.params`` (the same numbers the chip
models use); see :data:`LOADS`. The chips themselves are left out of the
circuit (``skip``) and replaced by :class:`sim.parts.power.RailLoad` sinks on
their power pads, so the budget is exact and independent of chip behaviour.

Checks (``run(board) -> [Check]``): total current vs a 1.5 A charger and a
500 mA PC port, LDO dissipation / junction temperature / headroom, F1 and
USB-A PTC hold margins (with ambient derating), USB-A port voltage, and the
copper IR drop on +5V / +3V3 / VBUS from the PCB data.

    py -3.12 -m sim.scenarios.budget
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

from sim import params
from sim.board_sim import BoardSim, build_board
from sim.parts.passive import PTCFuse
from sim.parts.power import Mcp1826, RailLoad, UsbCSource

#: Chips replaced by RailLoad sinks in the power scenarios.
CHIP_REFS = ("U1", "U2", "U3", "U5", "U6")
#: Nets modelled from copper in the power scenarios (others ideal, for speed).
POWER_NETS = frozenset({"+5V", "+3V3", "Net-(F1-Pad1)", "/VBUS1", "/VBUS2", "GND"})


@dataclass
class Check:
    """One pass/fail result of a scenario."""
    name: str
    value: float | str | None
    limit: float | str | None
    passed: bool
    note: str = ""

    def __str__(self) -> str:
        def f(x):
            return f"{x:.4g}" if isinstance(x, float) else str(x)
        return (f"[{'PASS' if self.passed else 'FAIL'}] {self.name}: {f(self.value)} "
                f"(limit {f(self.limit)}) {self.note}")


@dataclass(frozen=True)
class Load:
    """A supply current drawn from a rail at a component's power pins.

    ``pins`` are pin numbers of ``ref`` (current split evenly), or, with
    ``ext``, a connector label whose cable-side node the load hangs on.
    Currents are A for the profiles ``boot`` / ``typ`` / ``max``.
    """
    name: str
    ref: str
    pins: tuple[str, ...]
    rail: str
    boot: float
    typ: float
    max: float
    note: str = ""
    ext: bool = False

    def level(self, profile: str) -> float:
        return float(getattr(self, profile))


def _rp2040_core(f_sys: float, vcore: float) -> float:
    """DVDD current (A) scaled from the 'popcorn' figure: I ~ f * V^2 (RP2040 DS 5.5.4) [est]."""
    p = params.RP2040
    return p["I_DVDD_per_MHz_mA"] * 1e-3 * (f_sys / 1e6) * (vcore / p["DVDD_nom"]) ** 2


_RP, _FL, _PS, _SD, _HUB = (params.RP2040, params.W25Q128JV, params.APS6404L, params.SDCARD,
                            params.FE11S)
_CORE_DVI = _rp2040_core(_RP["sys_clk_dvi"], _RP["vreg_vout_overclock"])

#: Supply loads. Sources: sim.params (each entry there cites its datasheet table).
LOADS: tuple[Load, ...] = (
    Load("RP2040 core (VREG_VIN)", "U1", ("44",), "+3V3", _RP["I_DVDD_bootsel_mA"] * 1e-3,
         _CORE_DVI, 1.3 * _CORE_DVI, "252 MHz @ 1.2 V, f*V^2 scaling; max +30 % [est]"),
    Load("RP2040 USB_VDD", "U1", ("48",), "+3V3", _RP["I_USB_VDD_mA"] * 1e-3,
         _RP["I_USB_VDD_mA"] * 1e-3, _RP["I_USB_VDD_mA"] * 1e-3),
    Load("RP2040 IOVDD", "U1", ("1", "10", "22", "33", "42", "49"), "+3V3",
         _RP["I_IOVDD_static_mA"] * 1e-3, 3e-3, 10e-3,
         "static + SPI/PIO switching; TMDS low-side current returns to the TV's AVcc [est]"),
    Load("RP2040 ADC_AVDD", "U1", ("43",), "+3V3", _RP["I_ADC_AVDD_mA"] * 1e-3,
         _RP["I_ADC_AVDD_mA"] * 1e-3, _RP["I_ADC_AVDD_mA"] * 1e-3),
    Load("W25Q128 flash", "U2", ("8",), "+3V3", _FL["I_read_mA"] * 1e-3,
         _FL["I_read_mA"] * 1e-3, 25e-3, "XIP read; 25 mA = DS max"),
    Load("APS6404L PSRAM", "U3", ("8",), "+3V3", _PS["I_standby"], 0.4 * _PS["I_active_mA"] * 1e-3,
         _PS["I_active_mA"] * 1e-3, "typ = 40 % access duty [est]"),
    Load("microSD card", "J3", ("VDD",), "+3V3", _SD["I_idle_mA"] * 1e-3, 20e-3,
         _SD["I_max_default_mA"] * 1e-3, "typ 20 mA reading [est]; max = default-speed limit",
         ext=True),
    Load("FE1.1s hub", "U5", ("21",), "+3V3", _HUB["I_active_fs_mA"] * 1e-3,
         _HUB["I_active_fs_mA"] * 1e-3, _HUB["I_active_hs_mA"] * 1e-3,
         "typ = FS gamepads only, max = 4 ports HS"),
    Load("FSUSB42 mux", "U6", ("1",), "+3V3", params.FSUSB42["I_CC"], params.FSUSB42["I_CC"],
         params.FSUSB42["I_CC"]),
    Load("HDMI +5V pin", "J2", ("+5V",), "+5V", 0.0, 10e-3, params.HDMI_A["plus5V_min_I"],
         "sink draws <= 10 mA typ [verify]; source must be able to give 55 mA", ext=True),
    Load("USB-A P1 device", "J8", ("VBUS",), "/VBUS1", 0.0, 0.10,
         params.USB_A_RECEPTACLE["port_current_max"], "gamepad 100 mA typ [est]", ext=True),
    Load("USB-A P2 device", "J9", ("VBUS",), "/VBUS2", 0.0, 0.10,
         params.USB_A_RECEPTACLE["port_current_max"], "gamepad 100 mA typ [est]", ext=True),
)


def rail_totals(profile: str = "max", loads=LOADS) -> dict[str, float]:
    """Sum of the load table per rail (A), without the LED or the LDO."""
    out: dict[str, float] = {}
    for ld in loads:
        out[ld.rail] = out.get(ld.rail, 0.0) + ld.level(profile)
    return out


# ---------------------------------------------------------------------------
# Board set-up shared with power_up
# ---------------------------------------------------------------------------
def build_power_board(copper=POWER_NETS, skip=CHIP_REFS, board_data=None) -> BoardSim:
    """Board with the chips skipped (replaced by loads later) and U4 = MCP1826 model.

    ``board_data``: an in-memory ``sim.netlist.Board`` (default: board.json).
    """
    b = build_board(board_data, copper=copper, skip=set(skip))
    if "U4" not in b.mapped or not isinstance(b.circuit.parts.get("U4"), Mcp1826):
        b.add(Mcp1826("U4", b.node("U4", "1"), b.node("U4", "2"), b.node("U4", "3")))
    return b


def gnd_return(b: BoardSim, ref: str, ext: bool = False) -> str:
    """Node a load on ``ref`` returns its current to (the ref's own GND pad)."""
    if ext:
        return b.ext(ref, "GND")
    comp = b.board.components[ref]
    for num, pin in comp.pins.items():
        if pin.net == "GND":
            return b.node(ref, num)
    return "GND"


def attach_loads(b: BoardSim, level, loads=LOADS) -> dict[str, list[RailLoad]]:
    """Add a RailLoad per load pin. ``level(load)`` gives a float or waveform per pin total."""
    out: dict[str, list[RailLoad]] = {}
    for ld in loads:
        ret = gnd_return(b, ld.ref, ld.ext)
        lv = level(ld)
        n = len(ld.pins)
        share = (lambda t, lv=lv, n=n: lv(t) / n) if callable(lv) else lv / n
        if callable(lv) and hasattr(lv, "breakpoints"):
            share.breakpoints = lv.breakpoints
        parts = []
        for pin in ld.pins:
            node = b.ext(ld.ref, pin) if ld.ext else b.node(ld.ref, pin)
            parts.append(b.add(RailLoad(f"load:{ld.ref}.{pin}", node, ret, share)))
        out[ld.name] = parts
    return out


def add_source(b: BoardSim, advert: str = "1.5A", v: float = 5.0, **kw) -> UsbCSource:
    """USB-C source on the J1 plug (CC1 orientation)."""
    return b.add(UsbCSource("SRC", b.ext("J1", "VBUS"), b.ext("J1", "GND"), b.ext("J1", "CC1"),
                            v=v, advert=advert, **kw))


def fuses(b: BoardSim) -> dict[str, PTCFuse]:
    return {n: p for n, p in b.circuit.parts.items() if isinstance(p, PTCFuse)}


def solve_with_ptc_heating(b: BoardSim, t_amb: float, n_iter: int = 6):
    """DC point with every PTC at its self-heated steady temperature."""
    fs = fuses(b)
    for f in fs.values():
        f.t_amb, f.temp = t_amb, t_amb
    op = b.dc()
    for _ in range(n_iter):
        for f in fs.values():
            i = op.vd(*f.nodes) / f.resistance()
            f.temp = 0.5 * f.temp + 0.5 * (t_amb + i * i * f.resistance() * f.r_th)
        op = b.dc(guess=op.x)
    return op


# ---------------------------------------------------------------------------
# The scenario
# ---------------------------------------------------------------------------
def _case(b, src, loads, profile, v, t_amb):
    src.v_set = v
    for ld in LOADS:
        for p in loads[ld.name]:
            p.i = ld.level(profile) / len(ld.pins)
    return solve_with_ptc_heating(b, t_amb)


def run(board: BoardSim | None = None, t_amb: float = 25.0, t_amb_hot: float = 40.0,
        verbose: bool = False) -> list[Check]:
    """Run the budget checks. ``board`` must come from :func:`build_power_board`
    (or None to build one)."""
    b = board or build_power_board()
    src = b.circuit.parts.get("SRC") or add_source(b)
    loads = attach_loads(b, lambda ld: 0.0)
    ldo: Mcp1826 = b.circuit["U4"]
    mp = params.MCP1826S
    checks: list[Check] = []
    usb_a = params.USB_A_RECEPTACLE

    # --- A: max load, nominal 5.0 V, 1.5 A charger -------------------------------
    op = _case(b, src, loads, "max", 5.0, t_amb)
    i_max = src.current(op)
    checks.append(Check("total VBUS current (max load) vs 1.5 A source", i_max, 1.5,
                        i_max <= 1.5, f"source advertises {src.advert} "
                        f"(CC reads {src.sink_reads(op)})"))
    checks.append(Check("J1 VBUS contacts current", i_max, params.USB_C_RECEPTACLE["I_rating"],
                        i_max <= params.USB_C_RECEPTACLE["I_rating"], "sum of 4 VBUS pins"))
    rep = ldo.report(op)
    checks.append(Check("U4 output current vs rating", rep["I_out"], mp["I_out_max"],
                        rep["I_out"] <= mp["I_out_max"]))
    f = fuses(b)
    for ref, ta in (("F1", t_amb), ("F1", t_amb_hot)):
        hold = f[ref].i_hold_at(ta)
        i = abs(op.vd(*f[ref].nodes)) / f[ref].resistance()
        checks.append(Check(f"F1 hold margin at {ta:g} C (max load)", hold / i, 1.0, hold >= i,
                            f"I={i:.3f} A, I_hold derated {hold:.3f} A"))
    for ref, port in (("F2", "J8"), ("F3", "J9")):
        i = abs(op.vd(*f[ref].nodes)) / f[ref].resistance()
        for ta in (t_amb, t_amb_hot):
            hold = f[ref].i_hold_at(ta)
            checks.append(Check(f"{ref} hold margin at {ta:g} C ({port} at 500 mA)", hold / i,
                                1.0, hold >= i, f"I_hold derated {hold:.3f} A; PTC at "
                                f"{f[ref].temp:.0f} C, R={f[ref].resistance() * 1e3:.0f} mohm"))
        vport = op.vd(b.ext(port, "VBUS"), b.ext(port, "GND"))
        checks.append(Check(f"{port} VBUS at 500 mA (self-powered port)", vport,
                            usb_a["vbus_min_at_port"], vport >= usb_a["vbus_min_at_port"],
                            "USB 2.0 Table 7-7: 4.75 V self-powered, 4.40 V bus-powered hub"))
    limits = {"+5V": 0.050, "+3V3": 0.033, "Net-(F1-Pad1)": 0.020, "/VBUS1": 0.050,
              "/VBUS2": 0.050, "GND": 0.050}   # design limits [est]: 1 % of 3V3, 50 mV on 5 V
    for row in b.nets.summary(op, nets=list(limits), top=0):
        lim = limits[row["net"]]
        checks.append(Check(f"copper IR drop {row['net']}", abs(row["drop_V"]), lim,
                            abs(row["drop_V"]) <= lim,
                            f"worst pad {row['worst_pad']}, copper loss {row['P_W'] * 1e3:.2f} mW"))
    v3_min = min(op.v(n) - op.v(gnd_return(b, "U1")) for n in
                 (b.node("U1", p) for p in ("1", "10", "22", "33", "42", "48", "49")))
    checks.append(Check("+3V3 at RP2040 pads (min) vs USB_VDD_min", v3_min, _RP["USB_VDD_min"],
                        v3_min >= _RP["USB_VDD_min"]))
    if verbose:
        print(f"max load @5.0 V: I_src={i_max:.3f} A, U4 {rep}")

    # --- B: typical load from a 500 mA PC port ---------------------------------------
    src.advert = "default"
    op_t = _case(b, src, loads, "typ", 5.0, t_amb)
    i_typ = src.current(op_t)
    checks.append(Check("total VBUS current (typ load) vs 500 mA PC port", i_typ, 0.5,
                        i_typ <= 0.5, "two 100 mA gamepads"))
    op_b = _case(b, src, loads, "max", 5.0, t_amb)
    checks.append(Check("total VBUS current (max load) vs 500 mA PC port", src.current(op_b),
                        0.5, src.current(op_b) <= 0.5, "full gamepad draw needs a 1.5 A charger"))
    src.advert = "1.5A"

    # --- C: LDO heat at high VBUS, hot ambient -------------------------------------
    v_hi = params.USB_C_RECEPTACLE.get("V_max", 5.5)   # vSafe5V max, USB PD sec 7.1.5 [verify]
    op_h = _case(b, src, loads, "max", v_hi, t_amb_hot)
    rh = ldo.report(op_h)
    tj = ldo.junction_temp(rh["P_diss"], t_amb_hot)
    checks.append(Check(f"U4 dissipation at VBUS 5.5 V, max load", rh["P_diss"],
                        (mp["T_j_max"] - t_amb_hot) / ldo.theta_ja, tj <= mp["T_j_max"],
                        f"theta_JA {ldo.theta_ja:g} C/W"))
    checks.append(Check(f"U4 junction temp at {t_amb_hot:g} C ambient", tj, mp["T_j_max"],
                        tj <= mp["T_j_max"], f"shutdown at {mp['T_shutdown']:g} C"))

    # --- D: headroom at minimum VBUS ------------------------------------------------
    op_l = _case(b, src, loads, "max", 4.75, t_amb)
    rl = ldo.report(op_l)
    checks.append(Check("U4 headroom at VBUS 4.75 V (VIN-VOUT-Vdrop_max)", rl["headroom"], 0.0,
                        rl["headroom"] >= 0.0, f"VIN={rl['VIN']:.3f} V, I={rl['I_out']:.3f} A"))
    checks.append(Check("+3V3 regulation at VBUS 4.75 V", rl["VOUT"],
                        mp["VOUT_nom"] * (1 - mp["VOUT_tol"]),
                        rl["VOUT"] >= mp["VOUT_nom"] * (1 - mp["VOUT_tol"])))
    return checks


def main(argv=None) -> int:
    checks = run(verbose=True)
    for c in checks:
        print(c)
    print(f"{sum(c.passed for c in checks)}/{len(checks)} passed")
    print("load table (A):", {k: round(v, 4) for k, v in rail_totals("max").items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
