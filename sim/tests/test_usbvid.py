"""Tests for the USB / video models and scenarios (FSUSB42, FE1.1s, periph, scenarios)."""

from __future__ import annotations

import pytest

from sim import BOARD_JSON, params
from sim.chips.fe11s import PIN, Fe11s, rev_b_config_issues
from sim.chips.fsusb42 import Fsusb42
from sim.chips.periph import (HdmiSink, UsbGamepad, UsbPort, settle_dc, wired)
from sim.netlist import Board, load_board
from sim.parts.digital import Pin
from sim.parts.passive import Resistor, VSource
from sim.solver import Circuit


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _mux(sel_v=None, oe_v=0.0, vcc=3.3, sel_pulldown=None):
    ckt = Circuit()
    ckt.add(VSource("VCC", "VCC", "0", vcc))
    if sel_v is not None:
        ckt.add(VSource("VSEL", "SEL", "0", sel_v))
    if sel_pulldown:
        ckt.add(Resistor("RPD", "SEL", "0", sel_pulldown))
    ckt.add(VSource("VOE", "OE", "0", oe_v))
    nodes = {"VCC": "VCC", "SEL": "SEL", "~{OE}": "OE", "GND": "0", "D+": "DP", "D-": "DM",
             "HSD1+": "A+", "HSD1-": "A-", "HSD2+": "B+", "HSD2-": "B-"}
    mux = ckt.add(Fsusb42("U6", nodes))
    ckt.add(VSource("VDP", "DP", "0", 1.0))
    for n in ("A+", "B+"):
        ckt.add(Resistor(f"L{n}", n, "0", 1e3))
    return ckt, mux


def _without(board: Board, *refs: str) -> Board:
    """Copy of ``board`` with components removed (fault injection)."""
    b = Board.from_dict(board.to_dict())
    for r in refs:
        b.components.pop(r)
        b.nets = {n: [m for m in ms if m[0] != r] for n, ms in b.nets.items()}
    return b


@pytest.fixture(scope="module")
def board():
    return load_board(BOARD_JSON)


# ---------------------------------------------------------------------------
# FSUSB42
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("sel,route", [(0.0, "HSD1"), (3.3, "HSD2")])
def test_mux_route_and_ron(sel, route):
    ckt, mux = _mux(sel)
    op = settle_dc(ckt)
    assert mux.route == route
    node = "A+" if route == "HSD1" else "B+"
    other = "B+" if route == "HSD1" else "A+"
    r_on = params.FSUSB42["R_on_typ"]
    assert op.v(node) == pytest.approx(1e3 / (1e3 + r_on), rel=1e-4)   # divider with Ron
    assert op.v(other) < 1e-5                                           # off isolation


def test_mux_thresholds_and_indeterminate():
    ckt, mux = _mux(0.9)                 # between VIL 0.5 and VIH 1.3
    settle_dc(ckt)
    assert mux.sel_indeterminate
    ckt2, mux2 = _mux(1.35)
    settle_dc(ckt2)
    assert mux2.route == "HSD2" and not mux2.sel_indeterminate


def test_mux_floating_sel_detected_and_pulldown_fixes_it():
    ckt, mux = _mux(None)                # nothing on SEL
    settle_dc(ckt)
    assert mux.sel_indeterminate
    ckt, mux = _mux(None, sel_pulldown=100e3)
    settle_dc(ckt)
    assert not mux.sel_indeterminate and mux.route == "HSD1"


def test_mux_oe_high_and_unpowered_open_all():
    for kw in ({"oe_v": 3.3}, {"vcc": 0.0}):
        ckt, mux = _mux(0.0, **kw)
        op = settle_dc(ckt)
        assert mux.route is None
        assert op.v("A+") < 1e-5 and op.v("B+") < 1e-5


# ---------------------------------------------------------------------------
# FE1.1s
# ---------------------------------------------------------------------------
REV_B_OK = {"1": ("GND", False), "21": ("+3V3", False), "13": ("+3V3", False),
            "12": ("unconnected-12", True), "28": ("unconnected-28", True),
            "20": ("unconnected-20", True)}


def test_rev_b_config_ok_and_current_board_flags(board):
    assert rev_b_config_issues(REV_B_OK) == []
    u5 = board.components["U5"]
    pins = {n: (p.net, p.no_connect) for n, p in u5.pins.items()}
    # rev 1.1 A1: the board is now in the Rev B 3.3 V-only configuration
    assert rev_b_config_issues(pins) == []
    # the pre-rev-1.1 wiring (VDD5 on +3V3, pins 12/28 on /VD18) must still be flagged
    old = dict(pins, **{"20": ("+3V3", False), "12": ("/VD18", False), "28": ("/VD18", False)})
    text = " ".join(rev_b_config_issues(old))
    assert "pin 20" in text and "pin 12" in text and "pin 28" in text


def _hub_circuit(strap_pulldown=True, rext=2.7e3, xrst_high=True):
    ckt = Circuit()
    ckt.add(VSource("V33", "3V3", "0", 3.3))
    nodes = {str(k): f"h{k}" for k in range(1, 29)}
    nodes["1"], nodes["21"], nodes["18"] = "0", "3V3", "3V3"
    nodes["26"] = "3V3"
    ckt.add(Resistor("RRST", "h17", "3V3" if xrst_high else "0", 10e3))
    ckt.add(Resistor("REXT", "h14", "0", rext))
    if strap_pulldown:
        for pn in ("22", "24"):
            ckt.add(Resistor(f"RS{pn}", f"h{pn}", "0", 10e3))
    pad = UsbGamepad("PAD", "VB", "h11", "h10", i_active=0.2)
    ckt.add(VSource("VBUS", "VB", "0", 5.0))
    hub = ckt.add(Fe11s("U5", nodes, REV_B_OK, port_devices=[pad]))
    ckt.add(pad)
    host = ckt.add(UsbPort("HOST", "h16", "h15", "host", candidates=[hub]))
    return ckt, hub, pad, host


def test_hub_enumerates_gamepad_and_draws_current():
    ckt, hub, pad, host = _hub_circuit()
    op = settle_dc(ckt)
    assert hub.running and hub.configured and host.device is hub
    assert hub.enumerated_ports() == {1: "PAD"}
    assert pad.configured and pad.current(op) == pytest.approx(0.2, rel=1e-3)
    assert hub.load.currents(op)[0] == pytest.approx(params.FE11S["I_active_fs_mA"] * 1e-3,
                                                    rel=1e-3)
    assert hub.strap_floating == [] and hub.strap_values == {"22": 0, "24": 0}
    assert hub.rext_ohm == pytest.approx(2.7e3, rel=1e-3)
    # upstream pull-up seen by the host: 1.5k vs 15k
    assert op.v("h16") == pytest.approx(3.3 * 15 / 16.5, rel=1e-3)


def test_hub_floating_straps_and_reset():
    ckt, hub, *_ = _hub_circuit(strap_pulldown=False)
    settle_dc(ckt)
    assert len(hub.strap_floating) == 2
    ckt, hub, pad, host = _hub_circuit(xrst_high=False)
    op = settle_dc(ckt)
    assert not hub.running and host.device is None and not pad.configured
    assert op.v("h16") < 0.01


def test_wired_follows_low_r_only():
    ckt = Circuit()
    ckt.add(VSource("V", "a", "0", 1.0))
    ckt.add(Resistor("R1", "a", "b", 10.0))
    ckt.add(Resistor("R2", "b", "c", 15e3))
    ckt.compile()
    assert wired(ckt, "a", "b") and not wired(ckt, "a", "c")


# ---------------------------------------------------------------------------
# periph
# ---------------------------------------------------------------------------
def test_gamepad_limits_and_unconfigured_current():
    with pytest.raises(ValueError):
        UsbGamepad("X", "v", "p", "m", i_active=0.6)
    ckt = Circuit()
    ckt.add(VSource("VB", "v", "0", 5.0))
    pad = ckt.add(UsbGamepad("P", "v", "p", "m", i_unconfigured=0.3))
    op = settle_dc(ckt)
    assert pad.current(op) == pytest.approx(0.100, rel=1e-3)    # capped at one unit load
    assert op.v("p") == pytest.approx(3.3, abs=1e-3)            # pull-up, no host


def test_hdmi_sink_low_level_formula():
    ckt = Circuit()
    ckt.add(VSource("G", "g", "0", 0.0))
    ckt.add(Resistor("RS", "g", "line", 300.0))
    sink = ckt.add(HdmiSink("TV", {"D0+": "line"}))
    op = ckt.dc()
    assert sink.levels(op)["D0+"] == pytest.approx(3.3 * 300 / 350, rel=1e-6)
    assert sink.line_currents(op)["D0+"] == pytest.approx(3.3 / 350, rel=1e-6)


# ---------------------------------------------------------------------------
# scenarios
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def mux_result():
    from sim.scenarios import usb_mux
    return usb_mux.run(copper=False)


def test_usb_mux_scenario_routes(mux_result):
    st = {c["name"]: c["status"] for c in mux_result["checks"]}
    for name, status in st.items():
        if "FE1.1s" in name:
            continue                    # real board findings, checked below
        assert status == "PASS", name
    assert mux_result["steps"]["reset"]["route"] == "HSD1"
    assert mux_result["steps"]["game"]["hub"]["enumerated"] == {1: "PAD1", 2: "PAD2"}


def test_usb_mux_reports_current_board_hub_findings(mux_result):
    # rev 1.1 A1 fixed both: straps have R31/R32 10k pull-downs, power pins are Rev B
    st = {c["name"]: c["status"] for c in mux_result["checks"]}
    assert st["FE1.1s straps not floating"] == "PASS"
    assert st["FE1.1s Rev B power-pin config"] == "PASS"


def test_hdmi_levels_scenario():
    from sim.scenarios import hdmi_levels
    res = hdmi_levels.run()
    assert res["passed"]
    d0 = res["lanes"]["D0"]
    assert d0["V_P_low"] == pytest.approx(hdmi_levels.analytic_low(12), abs=0.01)
    assert 150 < d0["swing_P_mV"] < 1200
    assert d0["vdiff_pp_mV"] == pytest.approx(2 * d0["swing_P_mV"], rel=0.01)
    assert res["skew"]["lanes"]["CK"]["skew_ps"] < 595


def test_crystals_scenario():
    from sim.scenarios import crystals
    res = crystals.run()
    assert res["Y1"]["CL_eff"] == pytest.approx(10.5e-12)
    assert res["Y2"]["caps"] == []
    assert res["passed"]


def test_static_rules_current_board(board):
    from sim.scenarios import static_rules
    res = static_rules.run(board)
    fails = {r["name"] for r in res["fails"]}
    assert not any(f.startswith("U5") for f in fails), fails        # rev 1.1 A1 applied
    # removing a strap pull-down must bring the floating-strap failure back
    res_fault = static_rules.run(_without(board, "R31"))
    assert any("U5.22" in r["name"] for r in res_fault["fails"])
    assert all(r["status"] == "PASS" for r in res["checks"] if r["rule"] == "gpio_map")
    assert all(r["status"] == "PASS" for r in res["checks"] if r["rule"] == "pulls")


def test_static_rules_fault_injection(board):
    from sim.scenarios import static_rules
    res = static_rules.run(_without(board, "R30", "R1"))
    fails = {r["name"] for r in res["fails"]}
    assert "/USB_SEL pull-down" in fails and "Net-(J1-CC1) pull-down" in fails
    sel = next(r for r in res["checks"] if r["name"].startswith("U6.2"))
    assert sel["status"] == "WARN"                       # only the GPIO22 pad holds SEL
    # swapped firmware pin -> map rule fails
    fw = dict(static_rules.FIRMWARE_GPIO)
    fw[2], fw[3] = fw[3], fw[2]
    rows = static_rules.rule_gpio_map(board, fw)
    assert sum(r["status"] == "FAIL" for r in rows) == 2
