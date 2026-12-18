"""Tests for sim.pcb: formulas, graph solve on synthetic boards, and the real PCB."""
import math

import numpy as np
import pytest

from sim import pcb


def _pad(ref, num, net, x, y, w=1.0, h=1.0, layers=("F.Cu",)):
    return pcb.Pad(ref, num, net, x, y, w, h, 0.0, "rect", "smd", layers)


def _seg(net, a, b, w=0.2, layer="F.Cu"):
    return pcb.Segment(net, layer, w, a, b, math.dist(a, b))


# ---------------------------------------------------------------- formulas
def test_trace_resistance_hand_calc():
    # 10 mm x 0.2 mm x 35 um: 1.72e-8 * 0.01 / (0.2e-3 * 35e-6) = 24.57 mohm
    assert pcb.trace_resistance(10, 0.2) == pytest.approx(0.024571, rel=1e-4)


def test_via_resistance_hand_calc():
    # 0.4 mm drill: 1.72e-8 * 1.6e-3 / (pi * 0.425e-3 * 25e-6) = 0.824 mohm
    assert pcb.via_resistance(0.4) == pytest.approx(8.2446e-4, rel=1e-3)


def test_arc_length_semicircle():
    assert pcb._arc_length((0, 0), (1, 1), (2, 0)) == pytest.approx(math.pi, rel=1e-9)


# ---------------------------------------------------------------- synthetic graphs
def test_series_tracks_and_via():
    """Pad A -> 5 mm F.Cu -> via -> 5 mm B.Cu -> pad B."""
    bd = pcb.Board()
    bd.pads = [_pad("R1", "1", "N", 0, 0, 0.5, 0.5), _pad("R2", "1", "N", 10, 0, 0.5, 0.5, ("B.Cu",))]
    bd.segments = [_seg("N", (0, 0), (5, 0)), _seg("N", (5, 0), (10, 0), layer="B.Cu")]
    bd.vias = [pcb.Via("N", (5, 0), 0.8, 0.4, pcb.CU_LAYERS)]
    nc = pcb.build_net(bd, "N")
    # the full track length from the pad centre is counted (conservative, KiCad length convention)
    exp = 2 * pcb.trace_resistance(5, 0.2) + pcb.via_resistance(0.4)
    assert nc.routed
    assert nc.resistance("R1.1", "R2.1") == pytest.approx(exp, rel=1e-6)
    L, nv = nc.path_length("R1.1", "R2.1")
    assert nv == 1 and L == pytest.approx(10.0, abs=1e-6)


def test_parallel_tracks_halve_resistance():
    bd = pcb.Board()
    bd.pads = [_pad("A", "1", "N", 0, 0, 0.1, 2.2), _pad("B", "1", "N", 10, 0, 0.1, 2.2)]
    bd.segments = [_seg("N", (0, -1), (10, -1)), _seg("N", (0, 1), (10, 1))]
    nc = pcb.build_net(bd, "N")
    one = pcb.trace_resistance(10, 0.2)
    assert nc.resistance("A.1", "B.1") == pytest.approx(one / 2, rel=1e-3)


def test_t_junction_star_and_kron_network():
    """Track A-B with a stub to C joined mid-span (T junction)."""
    bd = pcb.Board()
    bd.pads = [_pad("A", "1", "N", 0, 0, 0.01, 0.01), _pad("B", "1", "N", 10, 0, 0.01, 0.01),
               _pad("C", "1", "N", 5, 5, 0.01, 0.01)]
    bd.segments = [_seg("N", (0, 0), (10, 0)), _seg("N", (5, 0), (5, 5))]
    nc = pcb.build_net(bd, "N")
    r5 = pcb.trace_resistance(5, 0.2)
    assert nc.resistance("A.1", "B.1") == pytest.approx(2 * r5, rel=1e-3)
    assert nc.resistance("A.1", "C.1") == pytest.approx(2 * r5, rel=1e-3)
    # star from A with B and C shorted: r5 + r5/2
    assert nc.resistance("A.1", ["B.1", "C.1"]) == pytest.approx(1.5 * r5, rel=1e-3)
    # pi-network from Kron reduction reproduces the same effective resistance
    net = nc.network()
    assert len(net) == 3
    g = {frozenset((a, b)): 1 / r for a, b, r in net}
    gab, gac, gbc = g[frozenset(("A.1", "B.1"))], g[frozenset(("A.1", "C.1"))], g[frozenset(("B.1", "C.1"))]
    r_ab = 1 / (gab + 1 / (1 / gac + 1 / gbc))
    assert r_ab == pytest.approx(2 * r5, rel=1e-6)


def test_unrouted_pad_is_island():
    bd = pcb.Board()
    bd.pads = [_pad("A", "1", "N", 0, 0), _pad("B", "1", "N", 10, 0), _pad("C", "1", "N", 20, 20)]
    bd.segments = [_seg("N", (0, 0), (10, 0))]
    nc = pcb.build_net(bd, "N")
    assert not nc.routed
    assert math.isinf(nc.resistance("A.1", "C.1"))
    assert np.isinf(nc.r_matrix()).any()


def test_pour_net_flagged_fixed_value():
    bd = pcb.Board()
    bd.pads = [_pad("A", "1", "GND", 0, 0), _pad("B", "1", "GND", 50, 0)]
    bd.zones["GND"] = ["F.Cu", "B.Cu"]
    nc = pcb.build_net(bd, "GND")
    assert nc.is_pour and nc.routed
    assert nc.resistance("A.1", "B.1") == pcb.R_POUR


def test_pair_partner_names():
    assert pcb._pair_partner("/TMDS_D0_P") == "/TMDS_D0_N"
    assert pcb._pair_partner("/USB_DP") == "/USB_DM"
    assert pcb._pair_partner("/USB1_DP_C") == "/USB1_DM_C"
    assert pcb._pair_partner("Net-(U5-DPU)") == "Net-(U5-DMU)"
    assert pcb._pair_partner("+3V3") is None


# ---------------------------------------------------------------- real board
@pytest.fixture(scope="module")
def real():
    if not pcb.PCB_PATH.exists():
        pytest.skip("master PCB not found")
    return pcb.analyze()


def test_real_board_counts(real):
    board, nets = real
    assert len(board.segments) > 500 and len(board.vias) > 50
    assert "GND" in board.zones and nets["GND"].is_pour


def test_real_all_signal_nets_routed(real):
    _, nets = real
    bad = [n for n, nc in nets.items() if len(nc.pads) > 1 and not nc.routed]
    assert bad == []


def test_real_segment_matches_sum_for_two_pad_net(real):
    """A 2-pad, via-free, unbranched net: R equals the sum of segment R."""
    _, nets = real
    nc = nets["Net-(U1-GPIO7)"]
    assert len(nc.vias) == 0
    s = sum(pcb.trace_resistance(x.length, x.width) for x in nc.segments)
    assert nc.resistance("U1.9", "R8.1") == pytest.approx(s, rel=0.05)


def test_real_power_report(real):
    _, nets = real
    pr = pcb.power_report(nets)
    for k in ("VBUS", "+5V", "+3V3", "+1V1", "/VBUS1", "/VBUS2"):
        assert k in pr and pr[k]["routed"], k
        assert 0 < pr[k]["r_worst_ohm"] < 0.5, k
    # the LDO input must sit close to the PTC (it carries the whole 3V3 load)
    assert pr["+5V"]["r_load_ohm"]["U4.1"] < 0.02


def test_real_diff_pairs(real):
    board, nets = real
    dp = pcb.diff_pairs(board, nets)
    assert set(dp["tmds_lanes"]) == {"CK", "D0", "D1", "D2"}
    for lane in dp["tmds_lanes"].values():
        assert lane["P"]["resistor"].startswith("R")
        assert lane["P"]["gpio_net"].startswith("Net-(U1-GPIO")
        assert lane["skew_mm"] >= 0
    assert "/USB_DP / /USB_DM" in dp["pairs"]


def test_json_export_roundtrip(real, tmp_path):
    data = pcb.build_json()
    assert "+3V3" in data["nets"] and "network" in data["nets"]["+3V3"]
    rec = data["nets"]["+3V3"]
    n = len(rec["terminals"])
    assert len(rec["r_matrix_ohm"]) == n and all(len(r) == n for r in rec["r_matrix_ohm"])
