"""Tests for sim.netlist and sim.params against the master schematic."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sim import BOARD_JSON, NET_PATH, SCH_PATH  # noqa: E402
from sim import netlist, params  # noqa: E402


@pytest.fixture(scope="module")
def board():
    return netlist.load_schematic(SCH_PATH)


def test_component_count(board):
    # 78 real parts (no #PWR / #FLG), the same count as the KiCad .net export.
    assert len(board.components) == 78
    assert not any(r.startswith("#") for r in board.components)
    # rev 1.1 A1: C30/C31 (/VD18) removed, R31/R32 strap pull-downs added
    assert len(board.by_prefix("R")) == 28
    assert len(board.by_prefix("C")) == 26
    assert len(board.by_prefix("U")) == 6


def test_gpio22_drives_mux_select(board):
    net = board.net_of("U1", "34")                       # GPIO22
    assert net == "/USB_SEL"
    assert board.net_by_pin_name("U6", "SEL") == net
    # 100 k pull-down R30 to GND keeps SEL low (USB-C) by default.
    assert board.components["R30"].value == "100k"
    assert set(board.components["R30"].pins[p].net for p in ("1", "2")) == {net, "GND"}


@pytest.mark.parametrize("gpio,j3_pin,name", [
    ("GPIO2", "5", "/SD_SCK"),     # CLK
    ("GPIO3", "3", "/SD_MOSI"),    # CMD
    ("GPIO4", "7", "/SD_MISO"),    # DAT0
    ("GPIO5", "2", "/SD_CS"),      # DAT3/CD
])
def test_sd_card_on_gpio2_5(board, gpio, j3_pin, name):
    assert board.net_by_pin_name("U1", gpio) == name
    assert board.net_of("J3", j3_pin) == name


@pytest.mark.parametrize("gpio,net,u3", [
    ("GPIO18", "/PSRAM_CS", "1"), ("GPIO19", "/PSRAM_SCK", "6"),
    ("GPIO20", "/PSRAM_MOSI", "5"), ("GPIO21", "/PSRAM_MISO", "2"),
])
def test_psram_on_gpio18_21(board, gpio, net, u3):
    assert board.net_by_pin_name("U1", gpio) == net
    assert board.net_of("U3", u3) == net


def test_hdmi_through_270r(board):
    for i, gpio in enumerate(range(6, 14)):
        net = board.net_by_pin_name("U1", f"GPIO{gpio}")
        refs = board.refs_on(net) - {"U1"}
        assert len(refs) == 1
        r = board.components[refs.pop()]
        assert r.value == "270"


def test_power_rails(board):
    assert board.net_by_pin_name("U4", "VI") == "+5V"
    assert board.net_by_pin_name("U4", "VO") == "+3V3"
    assert board.net_of("U1", "45") == "+1V1"            # VREG_VOUT
    assert board.net_info["+3V3"]["power"]
    assert {"F1", "F2", "F3", "U4", "J2"} <= board.refs_on("+5V")


def test_no_connect_flags(board):
    gp0 = board.components["U1"].pins["2"]               # GPIO0 is free
    assert gp0.no_connect
    assert gp0.net.startswith("unconnected-(U1-GPIO0")


def test_name_lookup_accepts_missing_slash(board):
    assert board.resolve_net("USB_SEL") == "/USB_SEL"


@pytest.mark.skipif(not NET_PATH.exists(), reason="no KiCad .net export")
def test_cross_check_nets_match_kicad(board):
    diffs = netlist.cross_check(board, netlist.load_kicad_netlist(NET_PATH))
    # Connectivity must match exactly; field differences (the .net is older
    # than the U4/F1/J7 field edits) are allowed.
    conn = [d for d in diffs if d.startswith(("net", "pin", "component"))
            or "pin type" in d]
    assert conn == []


def test_json_roundtrip(board, tmp_path):
    out = netlist.write_board_json(board, tmp_path / "b.json")
    again = netlist.load_board(out)
    assert again.nets == board.nets
    assert again.net_of("U6", "2") == "/USB_SEL"
    json.loads(out.read_text())


def test_committed_board_json_is_current(board):
    assert BOARD_JSON.exists(), "run: py -3.12 -m sim.netlist"
    cached = json.loads(BOARD_JSON.read_text(encoding="utf-8"))
    assert cached["sha256"] == board.sha256, "board.json is stale: py -3.12 -m sim.netlist"


def test_params_cover_every_active_part(board):
    for c in board.components.values():
        if c.ref[0] in "UJFYD" or c.ref.startswith("SW"):
            assert params.for_mpn(c.mpn) is not None, f"{c.ref} {c.mpn} has no params"


def test_crystal_load_math():
    cl = params.crystal_load_capacitance(15e-12, 15e-12, 3e-12)
    assert cl == pytest.approx(10.5e-12)
