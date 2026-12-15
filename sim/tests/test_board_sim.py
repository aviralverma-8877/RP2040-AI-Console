"""Tests for net_wire (sim.nets), the part registry and full-board assembly."""

import math

import pytest

from sim.board_sim import build_board, smoke_test
from sim.nets import NetModel, load_pcb_nets, net_wire
from sim.parts.passive import ISource, Resistor, VSource
from sim.registry import Registry, parse_value, register
from sim.solver import Circuit

RHO, T = 1.72e-8, 35e-6


def _track_r(length_mm, width_mm):
    return RHO * (length_mm * 1e-3) / (width_mm * 1e-3 * T)


@pytest.fixture(scope="module")
def pcb():
    data = load_pcb_nets()
    if data is None:
        pytest.skip("sim/data/pcb_nets.json missing")
    return data


# ---- net_wire -------------------------------------------------------------------
def test_net_wire_ir_drop_synthetic():
    """Three pads on a 0.2 mm x 50 mm + 0.2 mm x 25 mm track; 1 A to the far pad."""
    r1, r2 = _track_r(50, 0.2), _track_r(25, 0.2)
    rec = {"pads": ["U4.3", "C2.1", "U1.1"], "pour": False,
           "terminals": ["U4.3", "C2.1", "U1.1"],
           "network": [["U4.3", "C2.1", r1], ["C2.1", "U1.1", r2]],
           "star": {"hub": ["U4.3"]}}
    warn = []
    wire, nodes = net_wire("+3V3", rec["pads"], rec, warnings=warn)
    assert not warn
    assert nodes["U4.3"] == "+3V3" and nodes["U1.1"] == "+3V3@U1.1"
    ckt = Circuit()
    ckt.add(VSource("VS", "+3V3", "GND", 3.3))
    ckt.add(wire)
    ckt.add(ISource("LOAD", nodes["U1.1"], "GND", 1.0))
    op = ckt.dc()
    d = wire.drops(op)
    assert d["U1.1"] == pytest.approx(r1 + r2, rel=1e-6)          # 1 A * R
    assert d["C2.1"] == pytest.approx(r1, rel=1e-6)
    assert wire.power(op) == pytest.approx(r1 + r2, rel=1e-6)     # I^2 R
    assert wire.worst(op)[0] == "U1.1"
    assert abs(sum(wire.currents(op))) < 1e-9


def test_net_wire_ideal_without_pcb():
    wire, nodes = net_wire("/X", ["R1.1", "R2.2"], None)
    assert wire is None and set(nodes.values()) == {"/X"}


def test_net_wire_matches_pcb_r_matrix(pcb):
    """The stamped network reproduces sim.pcb's pad-to-pad resistance on +3V3."""
    rec = pcb["nets"]["+3V3"]
    wire, nodes = net_wire("+3V3", rec["pads"], rec)
    a, b = "U4.3", "U1.22"
    ia, ib = rec["terminals"].index(a), rec["terminals"].index(b)
    r_pcb = rec["r_matrix_ohm"][ia][ib]
    ckt = Circuit(gmin=1e-15)
    ckt.add(VSource("VS", nodes[a], "GND", 0.0))
    ckt.add(wire)
    ckt.add(ISource("I", nodes[b], "GND", -1.0))                 # inject 1 A into U1.22
    op = ckt.dc()
    assert op.v(nodes[b]) == pytest.approx(r_pcb, rel=1e-3)
    assert 0.05 < r_pcb < 1.0                                    # tens to hundreds of mohm


def test_net_wire_pour_star(pcb):
    rec = pcb["nets"]["GND"]
    wire, nodes = net_wire("GND", rec["pads"], rec, r_pour=1e-3)
    assert all(n.startswith("GND@") for n in nodes.values())
    ckt = Circuit()
    ckt.add(wire)
    ckt.add(ISource("I", "GND", nodes["U1.57"], 1.0))            # 1 A into the pad
    op = ckt.dc()
    assert op.v(nodes["U1.57"]) == pytest.approx(0.5e-3, rel=1e-6)


def test_netmodel_unrouted_pad_left_open():
    rec = {"pads": ["A1.1", "B1.1", "C1.1"], "pour": False, "terminals": ["A1.1", "B1.1"],
           "network": [["A1.1", "B1.1", 0.01]], "star": {"hub": ["A1.1"]}}
    m = NetModel.from_board({"/N": [("A1", "1"), ("B1", "1"), ("C1", "1")]},
                            {"meta": {}, "nets": {"/N": rec}})
    assert m.node("C1", "1") == "/N@C1.1" and any("C1.1" in w for w in m.warnings)
    m2 = NetModel.from_board({"/N": [("A1", "1"), ("B1", "1"), ("C1", "1")]},
                             {"meta": {}, "nets": {"/N": rec}}, unrouted="ideal")
    assert m2.node("C1", "1") == "/N"


# ---- registry ---------------------------------------------------------------------
@pytest.mark.parametrize("text,val", [("10k", 1e4), ("4k7", 4.7e3), ("15pF", 15e-12),
                                      ("2.7k 1%", 2.7e3), ("100nF", 1e-7), ("27", 27.0),
                                      ("1.5A", 1.5), ("10uF", 1e-5)])
def test_parse_value(text, val):
    assert parse_value(text) == pytest.approx(val)


def test_registry_hook_priority_and_failure():
    from sim.netlist import Component, Pin as SPin
    reg = Registry()
    comp = Component("U9", "Lib:Chip", "X", "ABC-123TR", "", pins={
        "1": SPin("1", "A", "passive", "/A"), "2": SPin("2", "B", "passive", "/B")})

    @reg.register(name="generic", lib_id="Lib:*")
    def _g(b):
        return Resistor(b.ref, b.node("1"), b.node("2"), 1.0)

    @reg.register(name="chip", mpn="ABC-123", priority=5)
    def _c(b):
        return [Resistor(b.ref, b.node("1"), b.node_named("B"), 2.0)]

    res = reg.build(comp, lambda r, p: {"1": "/A", "2": "/B"}[p])
    assert res.model == "chip" and res.parts[0].r == 2.0

    @reg.register(name="chip", mpn="ABC-123", priority=5)     # re-register replaces
    def _bad(b):
        raise RuntimeError("boom")

    res = reg.build(comp, lambda r, p: None)
    assert "boom" in res.reason and len(reg.entries) == 2


# ---- full board -------------------------------------------------------------------------
@pytest.fixture(scope="module")
def board():
    return build_board()


def test_board_builds_and_lists_unmapped(board):
    unm = {u.ref: u for u in board.unmapped}
    ics = {"U1", "U2", "U3", "U4", "U5", "U6"}
    # only ICs may lack a model, and each IC is either mapped or reported
    assert set(unm) <= ics
    assert all((r in unm) != (r in board.mapped) for r in ics)
    for u in unm.values():
        assert u.reason
    assert board.mapped["R3"].model == "resistor"
    assert board.mapped["Y1"].model == "crystal" and board.mapped["D1"].model == "led"
    assert board.mapped["F1"].model == "ptc_fuse"
    assert set(board.mechanical) == {"H1", "H2", "H3", "H4"}
    assert {"J1", "J2", "J3", "J7", "J8", "J9"} == set(board.interface)
    assert "UNMAPPED" in board.mapping_report() or not board.unmapped
    # every mapped component's parts are in the circuit
    n_comp = len(board.mapped) + len(board.unmapped)
    assert n_comp == len(board.board.components)


def test_board_nodes_are_pads(board):
    assert board.node("U4", "3") == "+3V3"
    assert board.node("U1", "22") == "+3V3@U1.22"
    assert board.ext("J1", "VBUS") in board.circuit.node_names
    assert "net:+3V3" in board.circuit


def test_board_dc_smoke():
    out = smoke_test(verbose=False)
    assert out["+5V"] == pytest.approx(5.0, abs=1e-3)
    # LED D1 through R3 (1k) from the 3.3 V stub: (3.3 - Vf) / 1k, Vf ~ 1.8 V
    assert 1.0e-3 < out["LDO_stub_current"] < 2.0e-3
    assert out["net_drops"] and all(math.isfinite(r["drop_V"]) for r in out["net_drops"])
