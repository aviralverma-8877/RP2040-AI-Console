"""Unit tests for the MNA solver core (sim/solver.py)."""

import math

import numpy as np
import pytest

from sim.parts import Behavioral, Part
from sim.parts.passive import Capacitor, ISource, Inductor, Resistor, VSource, ramp
from sim.solver import Circuit, ConvergenceError


def divider():
    ckt = Circuit()
    ckt.add(VSource("V1", "VIN", "GND", 5.0))
    ckt.add(Resistor("R1", "VIN", "OUT", 10e3))
    ckt.add(Resistor("R2", "OUT", "0", 10e3))
    return ckt


def test_divider_dc():
    op = divider().dc()
    assert op.v("OUT") == pytest.approx(2.5, rel=1e-7)          # gmin=1e-12 S per node
    assert op.i("V1") == pytest.approx(-5.0 / 20e3, rel=1e-7)   # SPICE sign: delivering < 0
    assert op.newton.converged


def test_report_power_balance():
    ckt = divider()
    op = ckt.dc()
    p_src = ckt["V1"].report(op)["P"]
    p_r = ckt["R1"].report(op)["P"] + ckt["R2"].report(op)["P"]
    assert p_src == pytest.approx(-p_r, rel=1e-7)
    assert ckt["R1"].report(op)["I"]["VIN"] == pytest.approx(2.5e-4)


def test_thevenin_source():
    ckt = Circuit()
    ckt.add(VSource("V1", "A", "0", 3.3, r=50.0))
    ckt.add(Resistor("RL", "A", "0", 50.0))
    assert ckt.dc().v("A") == pytest.approx(1.65)


def test_current_source_and_unknown_node():
    ckt = Circuit()
    ckt.add(ISource("I1", "0", "N", 1e-3))     # 1 mA pushed into N
    ckt.add(Resistor("R", "N", "0", 1e3))
    assert ckt.dc().v("N") == pytest.approx(1.0)

    class Bad(Part):
        def stamp(self, ctx):
            ctx.add_conductance("NOPE", "0", 1.0)
    ckt.add(Bad("X", ("N",)))
    with pytest.raises(KeyError, match="NOPE"):
        ckt.dc()


def test_vsource_loop_is_singular():
    ckt = Circuit()
    ckt.add(VSource("V1", "A", "0", 1.0))
    ckt.add(VSource("V2", "A", "0", 2.0))
    with pytest.raises(ConvergenceError):
        ckt.dc()


def test_floating_node_ok_with_gmin():
    ckt = Circuit()
    ckt.add(VSource("V1", "A", "0", 1.0))
    ckt.add(Capacitor("C", "A", "FLOAT", 1e-9))
    op = ckt.dc()
    assert abs(op.v("FLOAT")) < 1e-6


@pytest.mark.parametrize("method", ["be", "trap"])
def test_rc_charge_63pct_at_tau(method):
    R, C = 1e3, 1e-6
    tau = R * C
    ckt = Circuit()
    ckt.add(VSource("V1", "IN", "0", 1.0))
    ckt.add(Resistor("R", "IN", "OUT", R))
    ckt.add(Capacitor("C", "OUT", "0", C))
    res = ckt.transient(5 * tau, tau / 200, method=method, uic=True, adaptive=False)
    v_tau = float(np.interp(tau, res.t, res.v("OUT")))
    tol = 5e-3 if method == "be" else 1e-3
    assert v_tau == pytest.approx(1 - math.exp(-1), abs=tol)
    # Cap current equals the resistor current at the end (KCL).
    assert res.current("C")[-1] == pytest.approx(res.current("R")[-1], abs=1e-6)


def test_rc_adaptive_ramp_source():
    R, C = 1e3, 1e-6
    ckt = Circuit()
    ckt.add(VSource("V1", "IN", "0", ramp(0.0, 1e-3, 0.0, 5.0)))
    ckt.add(Resistor("R", "IN", "OUT", R))
    ckt.add(Capacitor("C", "OUT", "0", C))
    res = ckt.transient(10e-3, 1e-6)
    assert np.any(np.isclose(res.t, 1e-3, atol=1e-12))   # landed on the ramp corner
    assert res.v("OUT")[-1] == pytest.approx(5.0, abs=1e-3)
    assert len(res.t) < 2000                              # step grew


def test_rl_current_rise():
    L, R = 1e-3, 10.0
    ckt = Circuit()
    ckt.add(VSource("V1", "A", "0", 1.0))
    ckt.add(Resistor("R", "A", "B", R))
    ckt.add(Inductor("L", "B", "0", L))
    tau = L / R
    res = ckt.transient(5 * tau, tau / 500, method="trap", uic=True, adaptive=False)
    i_tau = float(np.interp(tau, res.t, res.i("L")))
    assert i_tau == pytest.approx(0.1 * (1 - math.exp(-1)), rel=2e-3)
    assert ckt.dc().i("L") == pytest.approx(0.1)


def test_scheduled_event_and_behavioral_hook():
    """A comparator chip samples OUT and drives FLAG; a scheduled event steps V1."""

    class Comparator(Behavioral):
        branches = 1

        def __init__(self, name, inp, out):
            super().__init__(name, (inp, out))
            self.level, self.new, self.t_edge = 0.0, 0.0, None

        def stamp(self, ctx):
            ctx.add_vsource(self.nodes[1], "0", self.level, 0, 100.0)

        def sample(self, t, sol):
            self.new = 3.3 if sol.v(self.nodes[0]) > 0.5 else 0.0
            return None

        def update(self, t):
            if self.new != self.level:
                self.level, self.t_edge = self.new, t
                return True
            return False

    ckt = Circuit()
    v1 = ckt.add(VSource("V1", "IN", "0", 0.0))
    ckt.add(Resistor("R", "IN", "OUT", 1e3))
    ckt.add(Capacitor("C", "OUT", "0", 1e-6))
    comp = ckt.add(Comparator("CMP", "OUT", "FLAG"))
    ckt.add(Resistor("RL", "FLAG", "0", 1e6))
    ckt.schedule(1e-3, lambda c, t: v1.set(1.0), "V1 -> 1 V")
    res = ckt.transient(4e-3, 1e-6)
    assert res.events and res.events[0][0] == pytest.approx(1e-3)
    # Crosses 0.5 V at 1 ms + tau*ln2.
    assert comp.t_edge == pytest.approx(1e-3 + 1e-3 * math.log(2), rel=0.02)
    assert res.v("FLAG")[-1] == pytest.approx(3.3, rel=1e-3)
