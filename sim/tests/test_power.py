"""Tests for sim/parts/power.py and the power_up / budget scenarios."""

import pytest

from sim import params
from sim.parts.passive import Capacitor, ISource, Resistor, VSource, step
from sim.parts.power import (Mcp1826, RailLoad, UsbCSource, classify_cc, output_cap_check)
from sim.solver import Circuit

MP = params.MCP1826S


def ldo_circuit(vin=5.0, load=None, c_out=None):
    c = Circuit()
    c.add(VSource("VIN", "IN", "GND", vin))
    u = c.add(Mcp1826("U4", "IN", "GND", "OUT"))
    if c_out:
        c.add(Capacitor("CO", "OUT", "GND", c_out, esr=0.01))
    if load is not None:
        c.add(load)
    return c, u


# ---------------------------------------------------------------- LDO, DC
def test_ldo_regulates_and_draws_iq():
    c, u = ldo_circuit(load=Resistor("RL", "OUT", "GND", 330.0))
    op = c.dc()
    assert op.v("OUT") == pytest.approx(3.3, rel=MP["load_reg"])
    rep = u.report(op)
    i_in = rep["I"]["IN"]
    assert i_in - rep["I_out"] == pytest.approx(MP["I_q_typ"], rel=0.01)


def test_ldo_dropout_is_resistive():
    c, u = ldo_circuit(vin=3.4, load=Resistor("RL", "OUT", "GND", 3.3))
    op = c.dc()
    rep = u.report(op)
    r_on = MP["V_dropout_typ"] / MP["I_out_max"]
    assert op.v("IN") - op.v("OUT") == pytest.approx(rep["I_out"] * r_on, rel=0.02)
    assert rep["in_dropout"] is False or rep["headroom"] < 0.05
    assert u.dropout(1.0) == pytest.approx(MP["V_dropout_typ"])
    assert u.dropout(1.0, worst=True) == pytest.approx(MP["V_dropout_max"])


def test_ldo_current_limit():
    c, u = ldo_circuit(load=Resistor("RL", "OUT", "GND", 0.05))
    rep = u.report(c.dc())
    assert rep["I_out"] == pytest.approx(MP["I_limit_typ"], rel=0.01)
    assert rep["current_limited"]


def test_ldo_off_below_uvlo():
    c, u = ldo_circuit(vin=2.0, load=Resistor("RL", "OUT", "GND", 100.0))
    assert abs(c.dc().v("OUT")) < 1e-3


# ---------------------------------------------------------------- LDO, transient
def test_ldo_soft_start_and_load_step():
    load = ISource("IL", "OUT", "GND", step(200e-6, 0.01, 0.5, 1e-6))
    c, u = ldo_circuit(load=load, c_out=10e-6)
    r = c.transient(320e-6, 1e-7, uic=True, dt_max=1e-6)
    t, v = r.t, r.v("OUT")
    t_on = u.t_on
    assert t_on is not None and t_on < 1e-6
    # ~90 % of VOUT near 0.9 t_ss into the ramp
    import numpy as np
    k = np.nonzero(v >= 0.9 * 3.3)[0][0]
    assert t[k] - t_on == pytest.approx(0.9 * u.t_ss, rel=0.25)
    assert v[(t > 20e-6) & (t < 200e-6)].max() < 3.3 * (1 + MP["VOUT_tol"])
    droop = 3.3 - v[t > 200e-6].min()
    assert 1e-3 < droop < 0.05
    assert v[-1] == pytest.approx(3.3 - 0.5 * u.r_out, abs=2e-3)


def test_ldo_thermal_shutdown():
    c = Circuit()
    c.add(VSource("VIN", "IN", "GND", 5.0))
    u = c.add(Mcp1826("U4", "IN", "GND", "OUT", theta_ja=1000.0, c_th=1e-6))
    c.add(Capacitor("CO", "OUT", "GND", 10e-6))
    c.add(Resistor("RL", "OUT", "GND", 6.6))
    r = c.transient(5e-3, 1e-6, uic=False, dt_max=20e-6)
    assert any("thermal shutdown" in e for _, e in r.events)
    assert u.tj_max_seen > MP["T_shutdown"]
    assert r.v("OUT").min() < 3.0


def test_junction_temp_and_cap_rule():
    u = Mcp1826("U4", "a", "GND", "b", t_amb=40.0)
    assert u.junction_temp(1.0) == pytest.approx(40.0 + MP["theta_JA"])
    assert output_cap_check(10e-6, 0.01)[0]
    assert not output_cap_check(0.47e-6, 0.01)[0]
    assert not output_cap_check(10e-6, 3.0)[0]
    f_small, z_small = u.loop_damping(1e-6)
    f_big, z_big = u.loop_damping(22e-6)
    assert f_small > f_big


# ---------------------------------------------------------------- USB-C source
@pytest.mark.parametrize("advert", ["default", "1.5A", "3.0A"])
@pytest.mark.parametrize("rail", [5.0, 3.3])
def test_rp_rd_advertisement(advert, rail):
    c = Circuit()
    s = c.add(UsbCSource("SRC", "VB", "G", "CC", advert=advert, rp_rail=rail))
    c.add(Resistor("RD", "CC", "G", 5.1e3))
    c.add(Resistor("RG", "G", "GND", 1e-3))
    c.add(Resistor("RL", "VB", "G", 10.0))
    op = c.dc()
    assert s.sink_reads(op) == advert
    assert s.source_sees(op.vd("CC", "G")) == "Rd"


def test_classify_open_and_invalid():
    assert classify_cc(0.0) == "open"
    assert classify_cc(0.65) == "invalid"


def test_source_needs_rd_before_vbus():
    for with_rd in (True, False):
        c = Circuit()
        s = c.add(UsbCSource("SRC", "VB", "GND", "CC", mode="attach", t_debounce=50e-6,
                             t_rise=100e-6))
        c.add(Resistor("RL", "VB", "GND", 100.0))
        c.add(Resistor("RD", "CC", "GND", 5.1e3 if with_rd else 1e9))
        r = c.transient(300e-6, 1e-6, uic=True)
        if with_rd:
            assert s.t_on == pytest.approx(50e-6, abs=2e-6)
            assert r.v("VB")[-1] == pytest.approx(5.0 * 100 / 100.1, rel=1e-3)
        else:
            assert s.t_on is None and abs(r.v("VB")).max() < 1e-6


def test_source_current_limit_and_resistance():
    c = Circuit()
    s = c.add(UsbCSource("SRC", "VB", "GND", r_source=0.1, i_limit=0.5))
    c.add(Resistor("RL", "VB", "GND", 1.0))
    assert s.current(c.dc()) == pytest.approx(0.5, rel=0.02)
    c = Circuit()
    s = c.add(UsbCSource("SRC", "VB", "GND", r_source=0.1))
    c.add(Resistor("RL", "VB", "GND", 4.9))
    op = c.dc()
    assert s.current(op) == pytest.approx(1.0, rel=1e-3) and op.v("VB") == pytest.approx(4.9, rel=1e-3)


def test_rail_load():
    c = Circuit()
    c.add(VSource("V", "R", "GND", 3.3))
    ld = c.add(RailLoad("L", "R", "GND", 0.1))
    assert ld.currents(c.dc())[0] == pytest.approx(0.1, rel=1e-4)
    c["V"].set(0.0)
    assert abs(ld.currents(c.dc())[0]) < 1e-9


# ---------------------------------------------------------------- board + scenarios
def test_u4_is_registered_on_the_board():
    from sim.board_sim import build_board
    b = build_board(copper=False, skip={"U1", "U2", "U3", "U5", "U6"})
    assert b.mapped["U4"].model == "ldo_mcp1826"
    assert isinstance(b.circuit["U4"], Mcp1826)


@pytest.fixture(scope="module")
def budget_checks():
    from sim.scenarios import budget
    return {c.name: c for c in budget.run()}


def test_budget_scenario(budget_checks):
    ch = budget_checks
    assert ch["total VBUS current (max load) vs 1.5 A source"].passed
    assert ch["total VBUS current (typ load) vs 500 mA PC port"].passed
    assert not ch["total VBUS current (max load) vs 500 mA PC port"].passed
    assert ch["U4 junction temp at 40 C ambient"].passed
    assert ch["U4 headroom at VBUS 4.75 V (VIN-VOUT-Vdrop_max)"].passed
    assert ch["+3V3 at RP2040 pads (min) vs USB_VDD_min"].passed
    # 1206L050 hold = 0.5 A = the port limit, so derating above 23 C fails it
    assert not ch["F2 hold margin at 40 C (J8 at 500 mA)"].passed
    for c in ch.values():
        assert c.value is not None


@pytest.fixture(scope="module")
def power_up_checks():
    from sim.scenarios import power_up
    return {c.name: c for c in power_up.run()}


def test_power_up_scenario(power_up_checks):
    ch = power_up_checks
    expected_fail = {"inrush charge into board caps (C*V) vs USB 2.0 10 uF x 5 V"}
    for name, c in ch.items():
        assert c.passed == (name not in expected_fail), str(c)
    assert len(ch) >= 15


def test_power_up_without_rd_fails():
    """Fault injection: remove R1 (CC1 Rd) -> the source never turns VBUS on."""
    from sim.scenarios import budget, power_up
    b = budget.build_power_board(copper=power_up.TRAN_NETS, skip=budget.CHIP_REFS + ("R1",))
    tl = power_up.Timeline(t_stop=0.5e-3)
    checks = {c.name: c for c in power_up.run(b, tl)}
    assert not checks["source detects Rd and enables VBUS"].passed
