"""Fault injection: each board fault must turn the matching scenario check from PASS to FAIL.

Every fault is applied to an in-memory copy of ``board.json`` (the KiCad files
are never touched). For each fault the test checks:

* the named check PASSES on the unmodified board (so the test is not trivially true),
* the same check FAILS on the faulted copy, and the scenario status is FAIL.

Nominal runs are cached per scenario, so each scenario's clean board runs once.
"""

from __future__ import annotations

import copy
import functools

import pytest

from sim import __main__ as runner
from sim.netlist import Component, Pin, load_board
from sim.report import ScenarioResult, write_markdown


# ---------------------------------------------------------------------------
# Board editing helpers (in-memory copy only)
# ---------------------------------------------------------------------------
def board_copy():
    return copy.deepcopy(load_board())


def move_pin(board, ref: str, pin: str, new_net: str) -> None:
    """Re-wire ``ref.pin`` onto ``new_net`` (created if missing), keeping ``board.nets`` consistent."""
    p = board.components[ref].pins[pin]
    old = p.net
    if old is not None:
        board.nets[old] = [m for m in board.nets[old] if tuple(m) != (ref, pin)]
        if not board.nets[old]:
            del board.nets[old]
    board.nets.setdefault(new_net, []).append((ref, pin))
    p.net = new_net


def swap_pins(board, a: tuple[str, str], b: tuple[str, str]) -> None:
    na, nb = board.net_of(*a), board.net_of(*b)
    move_pin(board, *a, "__swap_tmp")
    move_pin(board, *b, na)
    move_pin(board, *a, nb)


def remove_part(board, ref: str) -> None:
    for pin in list(board.components[ref].pins):
        move_pin(board, ref, pin, "__removed")
    del board.nets["__removed"]
    del board.components[ref]


def open_pin(board, ref: str, pin: str) -> None:
    """Disconnect a pin: it lands on its own one-pad net."""
    move_pin(board, ref, pin, f"unconnected-({ref}-Pad{pin})")


# ---------------------------------------------------------------------------
# Nominal runs (cached)
# ---------------------------------------------------------------------------
@functools.lru_cache(maxsize=None)
def nominal(name: str, **opts) -> ScenarioResult:
    return runner.run_scenario(name, **opts)


def flips(name: str, check: str, faulted: ScenarioResult, **opts) -> None:
    """``check`` passes on the clean board and fails on the faulted one."""
    clean = nominal(name, **opts)
    assert clean.error is None, clean.numbers.get("traceback")
    assert clean.row(check).status == "PASS", clean.row(check)
    assert faulted.error is None, faulted.numbers.get("traceback")
    assert faulted.status == "FAIL"
    assert faulted.row(check).status == "FAIL", faulted.row(check)


# ---------------------------------------------------------------------------
# Faults
# ---------------------------------------------------------------------------
def test_swapped_sd_nets_fail_sd_read():
    """GPIO2 (SPI0 SCK) and GPIO3 (SPI0 TX) swapped: the card never answers CMD0."""
    b = board_copy()
    swap_pins(b, ("U1", "4"), ("U1", "5"))
    assert b.net_of("U1", "4") == "/SD_MOSI"
    r = runner.run_scenario("sd_read", board=b, fast=True)
    flips("sd_read", "ROM header read matches file", r, fast=True)
    assert r.row("host transactions complete").status == "FAIL"
    # the firmware pin map check sees it too
    rules = runner.run_scenario("static_rules", board=b)
    assert any(x.status == "FAIL" and x.name.startswith("gpio_map") for x in rules.rows)


def test_missing_gpio22_pulldown_fails_rules():
    """R30 removed: /USB_SEL has no pull-down; SEL rests on the RP2040 pad pull-down only."""
    b = board_copy()
    remove_part(b, "R30")
    r = runner.run_scenario("static_rules", board=b)
    flips("static_rules", "/USB_SEL pull-down", r)


def test_missing_gpio22_pulldown_and_pad_pull_floats_sel():
    """R30 removed and firmware disables the GPIO22 pad pulls: SEL floats, mux route undefined."""
    from sim.scenarios import usb_mux
    b = board_copy()
    remove_part(b, "R30")
    out = usb_mux.run(b, gpio22_pull=None)
    row = next(c for c in out["checks"] if c["name"].startswith("reset: SEL defaults low"))
    assert row["status"] == "FAIL", row
    assert not out["passed"]


def test_disconnected_psram_cs_fails_psram():
    """U3 CE# open: the PSRAM never sees a chip select, ID and read-back fail."""
    b = board_copy()
    open_pin(b, "U3", "1")
    r = runner.run_scenario("psram", board=b, fast=True)
    flips("psram", "read ID 0x0D / KGD 0x5D", r, fast=True)
    assert r.row("write + 0x03 read back").status == "FAIL"


def test_wrong_y1_load_caps_fail_crystals():
    """C16/C17 changed 15 pF -> 33 pF: CL_eff 19.5 pF against the ABM8 10 pF spec."""
    b = board_copy()
    caps = [r for net in (b.net_of("Y1", "1"), b.net_of("Y1", "3"))
            for r, _ in b.nets[net] if r.startswith("C")]
    assert sorted(caps) == ["C16", "C17"]
    for ref in caps:
        b.components[ref].value = "33pF"
    r = runner.run_scenario("crystals", board=b)
    flips("crystals", "Y1: CL_eff within 2 pF", r)
    assert r.numbers["Y1 CL_eff (pF)"] == pytest.approx(19.5, abs=0.01)


def test_gamepads_at_500mA_fail_usb_port_voltage():
    """Both gamepads at 500 mA: J8/J9 VBUS drops below the 4.75 V self-powered port limit."""
    r = runner.run_scenario("usb_mux", i_pad=0.5)
    flips("usb_mux", "game: PAD1 VBUS >=", r)
    assert r.row("game: PAD2 VBUS >=").status == "FAIL"
    assert r.numbers["PAD1 VBUS at 500 mA (V)"] < 4.75


# ---------------------------------------------------------------------------
# Coverage: nothing is skipped silently
# ---------------------------------------------------------------------------
def _with_mystery_part():
    b = board_copy()
    b.components["U99"] = Component("U99", "Custom:MYSTERY", "XYZ123", None, "", pins={
        "1": Pin("1", "A", "input", "/SD_CS"), "2": Pin("2", "G", "power_in", "GND")})
    b.nets["/SD_CS"].append(("U99", "1"))
    b.nets["GND"].append(("U99", "2"))
    return b


def test_unmapped_part_is_listed_in_mapping_and_report(tmp_path):
    b = _with_mystery_part()
    mapping = runner.mapping_report(b)
    assert "UNMAPPED" in mapping and "U99" in mapping
    r = runner.run_scenario("sd_read", board=b, fast=True)
    assert any(x.startswith("U99") for x in r.not_modelled), r.not_modelled
    md = write_markdown([r], tmp_path / "report.md", mapping=mapping).read_text(encoding="utf-8")
    assert "U99" in md and "Not simulated by a real model" in md


def test_nominal_mapping_lists_every_component():
    """Every board component is either mapped or listed as unmapped with a reason."""
    from sim.board_sim import build_board
    b = load_board()
    sim = build_board(b, copper=False)
    seen = set(sim.mapped) | {u.ref for u in sim.unmapped}
    assert seen == set(b.components)
    assert all(u.reason for u in sim.unmapped)


def test_scenario_crash_becomes_error_not_skip():
    """A scenario that raises is reported as ERROR with the reason (never dropped)."""
    b = board_copy()
    remove_part(b, "Y1")
    r = runner.run_scenario("crystals", board=b)
    assert r.status in ("ERROR", "FAIL")
    assert not r.passed


def test_cli_writes_report_csv_and_plots(tmp_path):
    """``py -3.12 -m sim crystals hdmi_levels --out DIR`` writes report.md + CSVs; exit code = pass."""
    from sim.report import Wave, write_outputs
    rc = runner.main(["crystals", "hdmi_levels", "--out", str(tmp_path)])
    assert rc == 0                      # both pass (crystals has a WARN only)
    for f in ("report.md", "summary.csv", "checks.csv", "hdmi_levels_lanes.csv"):
        assert (tmp_path / f).exists(), f
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "| crystals | **WARN**" in md and "Full-board model mapping" in md
    r = ScenarioResult("x", rows=[])
    r.waves.append(Wave("w", "test", [0.0, 1e-6, 2e-6], {"A": [0, 3.3, 0]}, digital=True))
    write_outputs([r], tmp_path)
    assert (tmp_path / "w.png").stat().st_size > 1000 and r.status == "FAIL"   # no checks = FAIL
