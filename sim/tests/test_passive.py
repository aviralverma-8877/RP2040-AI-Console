"""Unit tests for sim/parts/passive.py."""

import math

import numpy as np
import pytest

from sim import params
from sim.parts.passive import (Capacitor, ConnectorPin, Crystal, Diode, ISource, PTCFuse, Resistor,
                               Switch, VSource)
from sim.solver import Circuit


def test_diode_forward_drop():
    """1N4148-like diode, 5 V through 430 ohm: about 10 mA and 0.69 V."""
    Is, n = 2.52e-9, 1.752
    ckt = Circuit()
    ckt.add(VSource("V1", "A", "0", 5.0))
    ckt.add(Resistor("R", "A", "K", 430.0))
    d = ckt.add(Diode("D1", "K", "0", is_=Is, n=n))
    op = ckt.dc()
    vd = op.v("K")
    i = (5.0 - vd) / 430.0
    assert op.newton.converged
    assert d.vf(i) == pytest.approx(vd, abs=1e-5)          # on the Shockley curve
    assert 0.65 < vd < 0.72
    assert d.currents(op)[0] == pytest.approx(i, rel=1e-4)


def test_diode_reverse_and_series_r():
    ckt = Circuit()
    ckt.add(VSource("V1", "A", "0", -5.0))
    ckt.add(Resistor("R", "A", "K", 1e3))
    ckt.add(Diode("D1", "K", "0", rs=1.0))
    op = ckt.dc()
    assert op.v("K") == pytest.approx(-5.0, abs=1e-6)       # blocks


def test_capacitor_esr_and_dc_open():
    ckt = Circuit()
    ckt.add(VSource("V1", "A", "0", 1.0))
    ckt.add(Resistor("R", "A", "B", 1e3))
    c = ckt.add(Capacitor("C", "B", "0", 1e-6, esr=0.1))
    assert ckt.dc().v("B") == pytest.approx(1.0, abs=1e-6)
    res = ckt.transient(1e-6, 1e-8, uic=True, adaptive=False)
    # First step: cap empty, ESR divides with R.
    assert res.v("B")[1] == pytest.approx(1.0 * 0.1 / 1000.1, rel=0.2)
    assert c.voltage >= 0


def test_switch_and_connector():
    ckt = Circuit()
    ckt.add(VSource("V1", "A", "0", 3.3))
    sw = ckt.add(Switch("SW1", "A", "B"))
    ckt.add(Resistor("RPD", "B", "0", 10e3))
    assert ckt.dc().v("B") < 1e-3
    sw.press()
    assert ckt.dc().v("B") == pytest.approx(3.3, rel=1e-4)
    j = ckt.add(ConnectorPin("J1.1", "B", "C", r_contact=0.03, i_rated=0.1))
    ckt.add(Resistor("RL", "C", "0", 3.3))
    op = ckt.dc()
    assert j.report(op)["over_rating"] is True
    j.set_mated(False)
    assert ckt.dc().v("C") < 1e-6


def ptc_circuit(i_load):
    """5 V Thevenin source through F1 into a load drawing ``i_load`` when cold."""
    ckt = Circuit()
    ckt.add(VSource("V1", "VBUS", "0", 5.0, r=0.01))
    f = ckt.add(PTCFuse.from_params("F1", "VBUS", "+5V", params.PTC_1206L150))
    ckt.add(Resistor("RL", "+5V", "0", 5.0 / i_load))
    return ckt, f


def test_ptc_holds_at_i_hold():
    ckt, f = ptc_circuit(params.PTC_1206L150["I_hold"])
    res = ckt.transient(30.0, 1e-3)
    assert not f.tripped
    assert f.temp < f.t_switch - 20
    assert res.v("+5V")[-1] > 4.8


def test_ptc_trips_on_fault():
    p = params.PTC_1206L150
    i_f, t_f = p["t_trip"]
    # Exact fault current from a current source: trip time is the calibration point.
    ckt = Circuit()
    ckt.add(ISource("I1", "0", "N", i_f))
    fi = ckt.add(PTCFuse.from_params("F1", "N", "0", p))
    ckt.transient(1.2 * t_f, 1e-4)
    assert fi.trip_time == pytest.approx(t_f, rel=0.05)
    # 5 V source into a dead short-ish load: trips later (less current), then collapses.
    ckt, f = ptc_circuit(i_f)
    res = ckt.transient(5 * t_f, 1e-4)
    assert f.tripped and t_f < f.trip_time < 2 * t_f
    i_end = abs(res.i("V1")[-1])
    assert i_end < 0.2                                     # current collapses after the trip
    assert any("F1 tripped" in e[1] for e in res.events)


def test_ptc_trips_at_i_trip():
    ckt, f = ptc_circuit(params.PTC_1206L150["I_trip"])
    ckt.transient(60.0, 1e-3)
    assert f.tripped


def test_crystal_bvd_and_load_math():
    x = Crystal.from_params("Y1", "XIN", "XOUT", params.ABM8_272)
    assert x.f_series == pytest.approx(12e6, rel=1e-9)
    cl = Crystal.load_capacitance(15e-12, 15e-12, 3e-12)
    assert cl == pytest.approx(10.5e-12)
    assert abs(x.pulling_ppm(cl)) < 20                    # small offset from 10 pF spec
    assert x.pulling_ppm(5e-12) > 0                      # lighter load runs fast
    ckt = Circuit()
    ckt.add(VSource("V1", "XIN", "0", 1.0))
    ckt.add(x)
    ckt.add(Resistor("R", "XOUT", "0", 1e6))
    op = ckt.dc()
    assert op.v("XOUT") == pytest.approx(0.0, abs=1e-3)  # DC blocked
    assert "Y1.Lm" in ckt


def test_lowercase_aliases():
    from sim.parts import passive
    assert passive.resistor is Resistor and passive.ptc_fuse is PTCFuse
    assert not math.isnan(Resistor("R", "a", "b", 1.0).r)
    assert np.isfinite(Diode("D", "a", "b").iv(5.0)[0])
