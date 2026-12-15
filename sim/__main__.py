"""Run the board scenarios: ``py -3.12 -m sim all`` or ``py -3.12 -m sim <scenario> ...``.

Each runner below calls one scenario module, turns its output into a
:class:`sim.report.ScenarioResult` and lists the parts that were stubbed,
skipped or unmapped. ``all`` also writes ``sim/out/report.md``, CSVs and PNG
waveforms (rails during power-up, QSPI boot trace, SD and PSRAM SPI traces
from the demo firmware).

Every runner takes ``board``: an in-memory ``sim.netlist.Board`` (default:
``sim/data/board.json``), so tests can run a scenario on a fault-injected copy.

Options::

    py -3.12 -m sim all                 # every scenario, outputs in sim/out/
    py -3.12 -m sim boot sd_read        # just these
    py -3.12 -m sim all --fast          # shorter variants (no FAT walk, no copper on SD/PSRAM)
    py -3.12 -m sim list                # scenario names and what they check
"""

from __future__ import annotations

import os

# Dense solves are ~20x slower with multi-threaded BLAS when several processes
# run (each solve is a small matrix). Must be set before numpy is imported.
for _k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, "1")

import argparse                                     # noqa: E402
import sys                                          # noqa: E402
import time                                         # noqa: E402
import traceback                                    # noqa: E402

from sim.report import (OUT_DIR, Row, ScenarioResult, Wave, format_detail,  # noqa: E402
                        format_table, rows_from, unmapped_lines, write_outputs)

CHIP_STUB_NOTE = "U1/U2/U3/U5/U6 replaced by RailLoad sinks (currents from budget.LOADS / sim.params)"


# ---------------------------------------------------------------------------
# Power
# ---------------------------------------------------------------------------
def run_power_up(board=None, **_) -> ScenarioResult:
    """USB-C attach -> VBUS -> F1 -> +5V -> U4 soft start -> +3V3, load steps, port plug-ins."""
    from sim.scenarios import budget as bu, power_up as pu
    b = bu.build_power_board(copper=pu.TRAN_NETS, board_data=board)
    b, res, tl, src = pu.simulate(b)
    r = ScenarioResult("power_up", run_power_up.__doc__, rows_from(pu.evaluate(b, res, tl, src)))
    r.not_modelled = [CHIP_STUB_NOTE] + unmapped_lines(b)
    series = {}
    for label, fn in (("VBUS at J1 plug", lambda: res.v(b.ext("J1", "VBUS"))),
                      ("+5V at U4 VIN", lambda: res.v(b.node("U4", "1"))),
                      ("+3V3 at U4 VOUT", lambda: res.v("+3V3")),
                      ("+3V3 at U1.22 (IOVDD)", lambda: res.v(b.node("U1", "22"))),
                      ("J8 VBUS (port 1)", lambda: res.vd(b.ext("J8", "VBUS"), b.ext("J8", "GND"))),
                      ("J9 VBUS (port 2)", lambda: res.vd(b.ext("J9", "VBUS"), b.ext("J9", "GND"))),
                      ("RP2040 RUN", lambda: res.v(b.node("U1", "26")))):
        try:
            series[label] = fn()
        except Exception as exc:
            r.rows.append(Row(f"waveform series {label}", "WARN", str(exc)))
    r.waves.append(Wave("power_up_rails", "Power-up: rails (USB-C attach, load steps, port plug-ins)",
                        res.t, series))
    r.waves.append(Wave("power_up_current", "Power-up: current from the USB-C source", res.t,
                        {"I VBUS (A)": -res.i(src)}, ylabel="A"))
    ldo = b.circuit["U4"]
    r.numbers["U4 I_out max (A)"] = float(max(-res.current("U4", 2)))
    r.numbers["U4 soft start (us)"] = ldo.t_ss * 1e6
    r.numbers["events"] = "; ".join(f"{t * 1e3:.3f} ms {e}" for t, e in res.events[:12])
    r.raw = {"board": b, "result": res}
    return r


def run_budget(board=None, **_) -> ScenarioResult:
    """DC power budget: source / port current, PTC hold margins, LDO heat and headroom, IR drops."""
    from sim.scenarios import budget as bu
    b = bu.build_power_board(board_data=board)
    checks = bu.run(b)
    r = ScenarioResult("budget", run_budget.__doc__, rows_from(checks))
    r.not_modelled = [CHIP_STUB_NOTE] + unmapped_lines(b)
    r.tables["loads"] = [{"load": ld.name, "ref": ld.ref, "rail": ld.rail, "boot_A": ld.boot,
                          "typ_A": ld.typ, "max_A": ld.max, "note": ld.note} for ld in bu.LOADS]
    for k, v in bu.rail_totals("max").items():
        r.numbers[f"max load on {k} (A)"] = v
    return r


# ---------------------------------------------------------------------------
# Boot + demo firmware
# ---------------------------------------------------------------------------
def _qspi_wave(out) -> Wave | None:
    u1, res = out.get("chip"), out.get("result")
    if u1 is None or res is None or len(res.t) < 3:
        return None
    series = {n: res.v(u1.pads[n].node) for n in ("QSPI_SS", "QSPI_SCLK", "QSPI_SD0", "QSPI_SD1")
              if n in u1.pads}
    return Wave("boot_qspi", "Normal boot: bootrom JEDEC ID + boot2 read on QSPI", res.t, series,
                digital=True, t_unit=1e-6)


def run_demo(board=None, t_max: float = 30e-3) -> dict:
    """Boot U1 from U2 and run the demo firmware with the SD card (J3) and PSRAM (U3) on the bus.

    The mini board holds U1, U2, the boot straps, the +1V1 caps and every part
    on the SD and PSRAM nets. The ``usb`` step is not run here (no hub/mux on
    the mini board); USB routing and enumeration are the ``usb_mux`` scenario.
    """
    from sim.chips.sdcard import SdCard
    from sim.data.make_sd_image import build_image, cluster_lba, fat16_find, fat16_open
    from sim.firmware import demo
    from sim.firmware.api import attach
    from sim.scenarios.boot import MiniBoard
    from sim.scenarios.psram import PSRAM_NETS
    from sim.scenarios.sd_read import SD_NETS
    extra = tuple(MiniBoard(board).refs_on(set(SD_NETS) | set(PSRAM_NETS)))
    mb = MiniBoard(board, extra_refs=extra)
    image = build_image()
    rb = lambda lba: image[lba * 512:(lba + 1) * 512]        # noqa: E731
    geo = fat16_open(rb)
    lba = cluster_lba(geo, fat16_find(rb, geo, "/NES/TEST.NES")[0])
    card = SdCard.in_socket(mb, "J3", image=image)
    mb.add(card)
    rows = demo.Results()
    attach(mb.u1, demo.main, results=rows, rom_lba=lba, steps=("usb_sel", "sd", "psram", "tmds"))
    done = lambda t: any("demo done" in s for _, s in mb.u1.log)   # noqa: E731
    res = mb.circuit.transient(t_max, 0.1e-6, method="be", stop=done)
    if not done(0):
        rows.add("demo finished", False, f"not done after {res.t[-1] * 1e3:.1f} ms")
    if mb.u1.mode != "app":
        rows.add("U1 booted into the application", False, f"mode={mb.u1.mode}")
    missing = [r for r in extra if r not in mb.parts]
    return {"rows": rows, "result": res, "mb": mb, "card": card, "extra": extra,
            "missing": missing, "rom_lba": lba}


def _spi_window(res, nodes: dict, cs_label: str, span: float, which: int):
    """``(t, series)`` zoomed on CS-low burst number ``which`` (-1 = last), or None."""
    import numpy as np
    t = res.t
    cs = res.v(nodes[cs_label])
    falls = np.flatnonzero((cs[:-1] > 1.65) & (cs[1:] <= 1.65))
    if not len(falls):
        return None
    if not -len(falls) <= which < len(falls):
        return None
    k = falls[which]
    t0 = t[k] - 0.5e-6
    w = (t >= t0) & (t <= t0 + span)
    return t[w], {lab: res.v(n)[w] for lab, n in nodes.items()}


def _demo_waves(res, u1) -> list[Wave]:
    """Zoomed SPI traces of the demo run: the SD CMD17 read and the PSRAM read ID."""
    node = lambda k: u1.gpio[k].node                              # noqa: E731
    sd = {"SD_CS GPIO5": node(5), "SD_SCK GPIO2": node(2), "SD_MOSI GPIO3": node(3),
          "SD_MISO GPIO4": node(4)}
    ps = {"PSRAM_CS GPIO18": node(18), "PSRAM_SCK GPIO19": node(19),
          "PSRAM_MOSI GPIO20": node(20), "PSRAM_MISO GPIO21": node(21)}
    waves = []
    for name, title, nodes, cs, span, which in (
            ("demo_sd_cmd17", "Demo firmware: SD CMD17 block read at 12.5 MHz (SPI0)", sd,
             "SD_CS GPIO5", 25e-6, -1),
            ("demo_psram", "Demo firmware: PSRAM 0x9F read ID (PIO SPI, 25 MHz)", ps,
             "PSRAM_CS GPIO18", 3e-6, 2)):
        win = _spi_window(res, nodes, cs, span, which)
        if win:
            waves.append(Wave(name, title, win[0], win[1], digital=True, t_unit=1e-6))
    return waves


def run_boot(board=None, **_) -> ScenarioResult:
    """Normal boot (JEDEC ID from U2, app starts), BOOTSEL boot (USB device), demo firmware run."""
    from sim.scenarios import boot
    r = ScenarioResult("boot", run_boot.__doc__)
    normal = boot.run_boot(False, board=board)
    r.rows += rows_from(normal["checks"], "normal: ")
    bsel = boot.run_boot(True, board=board)
    r.rows += rows_from(bsel["checks"], "BOOTSEL: ")
    w = _qspi_wave(normal)
    if w:
        r.waves.append(w)
    sup = normal.get("supply") or {}
    if sup:
        r.numbers["U1 3V3 current after boot (mA)"] = sup["total_3V3"] * 1e3
    d = run_demo(board)
    r.rows += [Row(f"demo: {x['step']}", x["status"], x["detail"]) for x in d["rows"]]
    r.rows += [Row(f"demo: {v}", "FAIL", f"t={t * 1e3:.3f} ms") for t, v in d["card"].violations]
    u3 = next((p for p in d["mb"].circuit.parts.values() if type(p).__name__ == "Aps6404l"), None)
    if u3 is not None:
        r.rows += [Row(f"demo: PSRAM {v}", "FAIL", f"t={t * 1e6:.2f} us") for t, v in u3.violations]
    res, u1 = d["result"], d["mb"].u1
    r.numbers["demo sim time (ms)"] = float(res.t[-1]) * 1e3
    r.not_modelled = ["mini board: only U1, U2, R27/SW2/SW1, +1V1 caps and "
                      + ", ".join(d["extra"]) + " are built; +3V3 is an ideal source",
                      "demo 'usb' step not run here (no FSUSB42/FE1.1s on the mini board); see usb_mux",
                      "no HDMI sink on the mini board: TMDS levels at the RP2040 pads only "
                      "(sink levels in hdmi_levels)"]
    r.not_modelled += [f"{ref}: not built (no model)" for ref in d["missing"]]
    try:
        r.waves += _demo_waves(res, u1)
    except Exception as exc:                  # traces are a bonus; never lose the checks
        r.rows.append(Row("demo SPI waveforms", "WARN", f"{type(exc).__name__}: {exc}"))
    r.raw = {"normal": normal, "bootsel": bsel, "demo": d}
    return r


# ---------------------------------------------------------------------------
# USB, memory, video, crystals, rules
# ---------------------------------------------------------------------------
def run_usb_mux(board=None, i_pad: float = 0.100, **_) -> ScenarioResult:
    """GPIO22 -> FSUSB42 SEL routing, PC on USB-C, hub enumeration of PAD1/PAD2, CC window."""
    from sim.scenarios import usb_mux
    out = usb_mux.run(board, i_pad=i_pad)
    r = ScenarioResult("usb_mux", run_usb_mux.__doc__, rows_from(out["checks"]))
    r.not_modelled = [f"{ref}: stub ({why})" for ref, why in
                      (("U1", "GPIO22 Pin + UsbPort PHY on its pads"), ("U2", "not built"),
                       ("U3", "not built"), ("U4", "ideal 3.3 V tie on VOUT"))]
    r.tables["steps"] = [{"step": k, **{x: v for x, v in s.items() if not isinstance(v, (dict, list))}}
                         for k, s in out["steps"].items()]
    g = out["steps"].get("game", {})
    for name, pad in (g.get("pads") or {}).items():
        r.numbers[f"{name} VBUS at {i_pad * 1e3:.0f} mA (V)"] = pad["VBUS_V"]
    if g.get("mux_dp_R_ohm") is not None:
        r.numbers["FSUSB42 D+ on-resistance (ohm)"] = g["mux_dp_R_ohm"]
    r.raw = out
    return r


def _sd_rows(out) -> list[Row]:
    rows = [Row("host transactions complete", "PASS" if out["error"] is None else "FAIL",
                str(out["error"] or "ok")),
            Row("ROM header read matches file", "PASS" if out["header"] == out["expected"] else "FAIL",
                (out["header"] or b"").hex(" ")),
            Row("iNES magic", "PASS" if out["is_ines"] else "FAIL"),
            Row("card protocol / timing violations", "PASS" if not out["violations"] else "FAIL",
                "; ".join(v for _, v in out["violations"]) or "none")]
    for fn, p in out["pullups"].items():
        rows.append(Row(f"pull-up {fn} ({p['net']})", "PASS" if p["ok"] else "FAIL", p["note"]))
    rows.append(Row("MISO samples between VIL and VIH", "PASS" if not out["misreads"] else "WARN",
                    str(out["misreads"])))
    return rows


def run_sd_read(board=None, fast: bool = False, copper: bool | None = None, **_) -> ScenarioResult:
    """SD card in J3 over SPI0 (GPIO2-5): init, FAT16 walk to /NES/TEST.NES, ROM header, pull-ups."""
    from sim.scenarios import sd_read
    copper = (not fast) if copper is None else copper
    out = sd_read.run(walk=not fast, copper=copper, board=board, t_max=0.1 if fast else 0.5)
    r = ScenarioResult("sd_read", run_sd_read.__doc__, _sd_rows(out))
    r.not_modelled = ["U1: stand-in SPI host (SpiHost) on its GPIO2-5 pads"] + \
        [x for x in unmapped_lines(out["sim"]) if not x.startswith("U1 ")]
    if out["miso_idle_v"] is not None:
        r.numbers["MISO idle (V)"] = out["miso_idle_v"]
    r.numbers["blocks read"] = str(out["blocks_read"])
    r.numbers["copper modelled"] = copper
    r.raw = out
    return r


def run_psram(board=None, fast: bool = False, copper: bool | None = None, **_) -> ScenarioResult:
    """APS6404L on GPIO18-21: reset, read ID, write/read back, fast read, CE# idle, SIO2/3 pulls."""
    from sim.scenarios import psram
    copper = (not fast) if copper is None else copper
    out = psram.run(copper=copper, board=board)
    m = out["measured"]
    rows = [Row("host transactions complete", "PASS" if out["error"] is None else "FAIL",
                str(out["error"] or "ok")),
            Row("read ID 0x0D / KGD 0x5D", "PASS" if (m.get("mfid"), m.get("kgd")) == (0x0D, 0x5D)
                else "FAIL", f"{m.get('mfid')} / {m.get('kgd')}"),
            Row("write + 0x03 read back", "PASS" if m.get("read03_ok") else "FAIL"),
            Row("0x0B fast read", "PASS" if m.get("read0b_ok") else "FAIL"),
            Row("CE# idle high with host released (R22)",
                "PASS" if m.get("ce_idle_V", 0) > 2.64 else "FAIL", f"{m.get('ce_idle_V', 0):.3f} V"),
            Row("PSRAM protocol / timing violations", "PASS" if not out["violations"] else "FAIL",
                "; ".join(v for _, v in out["violations"]) or "none"),
            Row("hardware SPI usable on GPIO18-21", "INFO", out["hw_spi"]["note"])]
    for tag in ("sio2", "sio3"):
        if f"{tag}_V" in m:
            rows.append(Row(f"{tag.upper()} held high (1-bit SPI)",
                            "PASS" if m[f"{tag}_V"] > 2.64 else "FAIL", f"{m[f'{tag}_V']:.3f} V"))
    r = ScenarioResult("psram", run_psram.__doc__, rows)
    r.not_modelled = ["U1: stand-in SPI host (PIO-lite) on its GPIO18-21 pads"] + \
        [x for x in unmapped_lines(out["sim"]) if not x.startswith("U1 ")]
    r.numbers["copper modelled"] = copper
    r.raw = out
    return r


def run_hdmi_levels(board=None, **_) -> ScenarioResult:
    """TMDS DC levels through the 270R series resistors into a 50R/3.3V sink, IOVSS current, skew."""
    from sim.scenarios import hdmi_levels
    out = hdmi_levels.run(board)
    r = ScenarioResult("hdmi_levels", run_hdmi_levels.__doc__, rows_from(out["checks"]))
    r.tables["lanes"] = [{"lane": k, **{x: v for x, v in d.items() if not isinstance(v, tuple)}}
                         for k, d in out["lanes"].items()]
    d0 = out["lanes"].get("D0", {})
    r.numbers["D0 swing (mV)"] = d0.get("swing_P_mV")
    r.numbers["D0 Vcm (V)"] = d0.get("vcm_V")
    r.numbers["hand formula low level (V)"] = out["formula_low_V"]
    r.not_modelled = ["U1: Pin stubs on GPIO6-13 (12 mA drive)", "HDMI sink: 50 ohm to 3.3 V per line",
                      "DC levels only: no 252 Mb/s edges, no eye, no cable"]
    r.raw = out
    return r


def run_crystals(board=None, **_) -> ScenarioResult:
    """Y1 (RP2040) and Y2 (FE1.1s) load capacitance, pulling, oscillation margin, drive level."""
    from sim.scenarios import crystals
    out = crystals.run(board)
    r = ScenarioResult("crystals", run_crystals.__doc__, rows_from(out["checks"]))
    y1 = out["Y1"]
    if "CL_eff" in y1:
        r.numbers["Y1 CL_eff (pF)"] = y1["CL_eff"] * 1e12
        r.numbers["Y1 pulling (ppm)"] = y1["pulling_ppm"]
    if "CL_eff" in out["Y2"]:
        r.numbers["Y2 CL_eff (pF)"] = out["Y2"]["CL_eff"] * 1e12
    r.not_modelled = ["oscillator start-up is not simulated in time; gm / Cm are estimates"]
    r.raw = out
    return r


def run_static_rules(board=None, **_) -> ScenarioResult:
    """Netlist rules: power pins, floating inputs, NC pins, firmware GPIO map, pull-ups/downs."""
    from sim.scenarios import static_rules
    out = static_rules.run(board)
    r = ScenarioResult("static_rules", run_static_rules.__doc__, rows_from(out["checks"]))
    r.raw = out
    return r


SCENARIOS = {
    "power_up": run_power_up, "budget": run_budget, "boot": run_boot, "usb_mux": run_usb_mux,
    "sd_read": run_sd_read, "psram": run_psram, "hdmi_levels": run_hdmi_levels,
    "crystals": run_crystals, "static_rules": run_static_rules,
}


def run_scenario(name: str, board=None, **opts) -> ScenarioResult:
    """Run one scenario; an exception becomes an ERROR result (never a silent skip)."""
    t0 = time.time()
    try:
        r = SCENARIOS[name](board=board, **opts)
    except Exception as exc:
        r = ScenarioResult(name, (SCENARIOS[name].__doc__ or "").strip(),
                           error=f"{type(exc).__name__}: {exc}")
        r.numbers["traceback"] = traceback.format_exc(limit=6)
    r.seconds = time.time() - t0
    return r


def mapping_report(board=None) -> str:
    """Which model every component of the full board maps to, and what is unmapped."""
    from sim.board_sim import build_board
    try:
        return build_board(board, copper=False).mapping_report()
    except Exception as exc:
        return f"mapping failed: {type(exc).__name__}: {exc}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="py -3.12 -m sim", description=__doc__.splitlines()[0])
    ap.add_argument("names", nargs="*", default=["all"],
                    help=f"'all', 'list' or scenario names: {', '.join(SCENARIOS)}")
    ap.add_argument("--fast", action="store_true", help="shorter SD/PSRAM runs (no FAT walk, ideal nets)")
    ap.add_argument("--out", default=str(OUT_DIR), help="output folder (default sim/out)")
    ap.add_argument("--no-plots", action="store_true", help="skip PNGs")
    ap.add_argument("-v", "--verbose", action="store_true", help="print every check")
    a = ap.parse_args(argv)
    if a.names == ["list"]:
        for n, fn in SCENARIOS.items():
            print(f"{n:13s} {(fn.__doc__ or '').strip().splitlines()[0]}")
        return 0
    names = list(SCENARIOS) if "all" in a.names else a.names
    bad = [n for n in names if n not in SCENARIOS]
    if bad:
        ap.error(f"unknown scenario(s) {bad}; choose from {list(SCENARIOS)}")
    results = []
    for n in names:
        print(f"-- running {n} ...", flush=True)
        r = run_scenario(n, fast=a.fast)
        results.append(r)
        print(format_detail(r, show_pass=a.verbose), flush=True)
    mapping = mapping_report()
    paths = write_outputs(results, a.out, mapping=mapping, plot=not a.no_plots)
    print()
    print(format_table(results))
    print(f"report: {paths[0]}  ({len(paths)} files in {a.out})")
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
