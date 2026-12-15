"""Uniform scenario results and the report writers (terminal table, Markdown, CSV, PNG).

The scenario modules return different shapes (``budget.Check`` lists, dicts
with ``checks`` of ``{"name", "status", "detail"}``, boot tuples, the SD /
PSRAM ``ok`` dicts). :func:`rows_from` turns any of them into :class:`Row`
objects, and :class:`ScenarioResult` holds one scenario's rows plus the
numbers, tables, waveforms and the list of parts that were *not* simulated
by a real model (stubs, skipped or unmapped refs), so nothing is dropped
silently.

Outputs (:func:`write_outputs`) in ``sim/out/``:

* ``report.md``: the pass/fail table, every check, the key numbers, the
  model-coverage list and the board mapping report;
* ``summary.csv`` and ``checks.csv``; ``<scenario>_<table>.csv`` per table;
* ``<wave>.csv`` and ``<wave>.png`` per waveform (matplotlib, Agg backend).
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field
from pathlib import Path

from sim import REPO_ROOT

OUT_DIR = REPO_ROOT / "sim" / "out"
STATUSES = ("PASS", "WARN", "FAIL", "INFO", "ERROR")


@dataclass
class Row:
    """One check: ``status`` is PASS, WARN, FAIL or INFO."""
    name: str
    status: str
    detail: str = ""


@dataclass
class Wave:
    """A waveform to save as CSV + PNG.

    ``series`` maps a label to an array the same length as ``t``. ``digital``
    plots each series in its own stacked strip (SPI traces); otherwise all
    series share one axis (rails).
    """
    name: str
    title: str
    t: object
    series: dict
    ylabel: str = "V"
    digital: bool = False
    t_unit: float = 1e-3          # plot time axis unit (1e-3 = ms)


@dataclass
class ScenarioResult:
    """Normalised result of one scenario run."""
    name: str
    description: str = ""
    rows: list[Row] = field(default_factory=list)
    seconds: float = 0.0
    error: str | None = None
    numbers: dict = field(default_factory=dict)
    not_modelled: list[str] = field(default_factory=list)
    tables: dict = field(default_factory=dict)
    waves: list[Wave] = field(default_factory=list)
    raw: object = None

    @property
    def status(self) -> str:
        """ERROR if the run raised, else FAIL > WARN > PASS over the rows."""
        if self.error:
            return "ERROR"
        st = {r.status for r in self.rows}
        if "FAIL" in st:
            return "FAIL"
        if not self.rows:
            return "FAIL"            # a scenario that checked nothing did not pass
        return "WARN" if "WARN" in st else "PASS"

    @property
    def passed(self) -> bool:
        return self.status in ("PASS", "WARN")

    def counts(self) -> dict[str, int]:
        return {s: sum(r.status == s for r in self.rows) for s in ("PASS", "WARN", "FAIL", "INFO")}

    def row(self, name_part: str) -> Row:
        """First row whose name contains ``name_part`` (KeyError if none)."""
        for r in self.rows:
            if name_part in r.name:
                return r
        raise KeyError(f"{self.name}: no check matching {name_part!r}")

    def failed(self) -> list[Row]:
        return [r for r in self.rows if r.status == "FAIL"]


# ---------------------------------------------------------------------------
# Normalising the scenario outputs
# ---------------------------------------------------------------------------
def _fmt(x) -> str:
    if isinstance(x, float):
        return f"{x:.4g}"
    return "" if x is None else str(x)


def rows_from(checks, prefix: str = "") -> list[Row]:
    """Rows from ``budget.Check`` objects, check dicts or ``(name, ok, detail)`` tuples."""
    rows = []
    for c in checks:
        if isinstance(c, Row):
            r = c
        elif isinstance(c, dict):
            name = c.get("name", "?")
            if c.get("rule"):
                name = f"{c['rule']}: {name}"
            r = Row(name, str(c.get("status", "FAIL")).upper(), str(c.get("detail", "")))
        elif isinstance(c, tuple):
            name, ok, *rest = c
            r = Row(name, "PASS" if ok else "FAIL", str(rest[0]) if rest else "")
        else:                                   # budget.Check-like
            detail = f"{_fmt(c.value)} (limit {_fmt(c.limit)})"
            if getattr(c, "note", ""):
                detail += f"; {c.note}"
            r = Row(c.name, "PASS" if c.passed else "FAIL", detail)
        rows.append(Row(prefix + r.name, r.status, r.detail))
    return rows


def unmapped_lines(sim) -> list[str]:
    """``"REF (value): reason"`` for each unmapped part of a ``BoardSim``-like object."""
    out = []
    for u in getattr(sim, "unmapped", []) or []:
        out.append(f"{u.ref} ({u.value}): {u.reason}")
    for mod, err in (getattr(sim, "plugin_errors", None) or {}).items():
        out.append(f"plugin {mod} failed to import: {err}")
    return out


# ---------------------------------------------------------------------------
# Terminal table
# ---------------------------------------------------------------------------
def format_table(results: list[ScenarioResult]) -> str:
    """Fixed-width pass/fail table for the terminal."""
    head = f"{'scenario':14s} {'status':6s} {'pass':>4s} {'warn':>4s} {'fail':>4s} {'time':>7s}  first failure"
    lines = [head, "-" * len(head)]
    for r in results:
        c = r.counts()
        first = r.error or next((f"{x.name}: {x.detail}" for x in r.rows if x.status == "FAIL"), "")
        if len(first) > 70:
            first = first[:67] + "..."
        lines.append(f"{r.name:14s} {r.status:6s} {c['PASS']:4d} {c['WARN']:4d} {c['FAIL']:4d} "
                     f"{r.seconds:6.1f}s  {first}")
    n_ok = sum(r.passed for r in results)
    lines.append(f"{n_ok}/{len(results)} scenarios pass (WARN counts as pass)")
    return "\n".join(lines)


def format_detail(r: ScenarioResult, show_pass: bool = False) -> str:
    lines = [f"== {r.name}: {r.status} ({r.seconds:.1f} s)"]
    if r.error:
        lines.append(f"  ERROR {r.error}")
    for row in r.rows:
        if show_pass or row.status != "PASS":
            lines.append(f"  [{row.status}] {row.name}: {row.detail}")
    for k, v in r.numbers.items():
        lines.append(f"  {k} = {_fmt(v)}")
    for n in r.not_modelled:
        lines.append(f"  not modelled: {n}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------
def _md_escape(s: str) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def write_markdown(results: list[ScenarioResult], path: Path, mapping: str = "",
                   files: list[str] = ()) -> Path:
    lines = ["# RP2040 retro console: simulation report", "",
             "Generated by `py -3.12 -m sim`. PASS/WARN/FAIL per scenario; WARN = passes "
             "but rests on an estimate or has no margin. See `sim/README.md` for what "
             "the simulator cannot check.", "",
             "| scenario | status | pass | warn | fail | time (s) |",
             "|---|---|---|---|---|---|"]
    for r in results:
        c = r.counts()
        lines.append(f"| {r.name} | **{r.status}** | {c['PASS']} | {c['WARN']} | {c['FAIL']} | "
                     f"{r.seconds:.1f} |")
    for r in results:
        lines += ["", f"## {r.name}: {r.status}", "", r.description, ""]
        if r.error:
            lines += [f"**Run error:** `{_md_escape(r.error)}`", ""]
        if r.rows:
            lines += ["| status | check | detail |", "|---|---|---|"]
            lines += [f"| {x.status} | {_md_escape(x.name)} | {_md_escape(x.detail)} |"
                      for x in r.rows]
        if r.numbers:
            lines += ["", "Key numbers:", ""]
            lines += [f"- {k}: {_md_escape(_fmt(v))}" for k, v in r.numbers.items()]
        if r.not_modelled:
            lines += ["", "Not simulated by a real model in this scenario (stubs / unmapped):", ""]
            lines += [f"- {_md_escape(n)}" for n in r.not_modelled]
        for w in r.waves:
            lines += ["", f"![{w.title}]({w.name}.png)"]
    if mapping:
        lines += ["", "## Full-board model mapping", "", "```", mapping, "```"]
    if files:
        lines += ["", "## Files", ""] + [f"- `{f}`" for f in files]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def write_csvs(results: list[ScenarioResult], out: Path) -> list[Path]:
    paths = []
    p = out / "summary.csv"
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["scenario", "status", "pass", "warn", "fail", "seconds", "error"])
        for r in results:
            c = r.counts()
            w.writerow([r.name, r.status, c["PASS"], c["WARN"], c["FAIL"], f"{r.seconds:.2f}",
                        r.error or ""])
    paths.append(p)
    p = out / "checks.csv"
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["scenario", "status", "check", "detail"])
        for r in results:
            for x in r.rows:
                w.writerow([r.name, x.status, x.name, x.detail])
    paths.append(p)
    for r in results:
        for tname, rows in r.tables.items():
            if not rows:
                continue
            p = out / f"{r.name}_{tname}.csv"
            keys = list(dict.fromkeys(k for row in rows for k in row))
            with p.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=keys)
                w.writeheader()
                for row in rows:
                    w.writerow({k: _fmt(v) for k, v in row.items()})
            paths.append(p)
    return paths


def write_wave(w: Wave, out: Path, plot: bool = True) -> list[Path]:
    """Save ``w`` as CSV (and PNG when ``plot``). Long waves are decimated for the CSV."""
    import numpy as np
    t = np.asarray(w.t, dtype=float)
    cols = {k: np.asarray(v, dtype=float) for k, v in w.series.items()}
    step = max(1, math.ceil(len(t) / 20000))
    p_csv = out / f"{w.name}.csv"
    with p_csv.open("w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f)
        wr.writerow(["t_s", *cols])
        for k in range(0, len(t), step):
            wr.writerow([f"{t[k]:.9g}", *(f"{c[k]:.6g}" for c in cols.values())])
    paths = [p_csv]
    if plot:
        paths.append(_plot(w, t, cols, out / f"{w.name}.png"))
    return paths


def _plot(w: Wave, t, cols: dict, path: Path) -> Path:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    unit = {1e-3: "ms", 1e-6: "us", 1.0: "s"}.get(w.t_unit, "s")
    x = t / w.t_unit
    if w.digital:
        fig, axes = plt.subplots(len(cols), 1, sharex=True, figsize=(10, 1.1 * len(cols) + 1))
        axes = [axes] if len(cols) == 1 else list(axes)
        for ax, (label, y) in zip(axes, cols.items()):
            ax.plot(x, y, lw=0.8, drawstyle="steps-post")
            ax.set_ylabel(label, rotation=0, ha="right", fontsize=8)
            ax.set_ylim(-0.3, 3.8)
            ax.set_yticks([0, 3.3])
            ax.grid(alpha=0.3)
        axes[-1].set_xlabel(f"time ({unit})")
        axes[0].set_title(w.title)
    else:
        fig, ax = plt.subplots(figsize=(10, 4.5))
        for label, y in cols.items():
            ax.plot(x, y, lw=1.2, label=label)
        ax.set_xlabel(f"time ({unit})")
        ax.set_ylabel(w.ylabel)
        ax.set_title(w.title)
        ax.grid(alpha=0.3)
        ax.legend(loc="best", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)
    return path


def write_outputs(results: list[ScenarioResult], out: Path = OUT_DIR, mapping: str = "",
                  plot: bool = True) -> list[Path]:
    """Write every output file; returns their paths (report.md first)."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    paths = write_csvs(results, out)
    for r in results:
        for w in r.waves:
            try:
                paths += write_wave(w, out, plot)
            except Exception as exc:              # a plot must not lose the report
                r.rows.append(Row(f"waveform {w.name} written", "WARN", f"{type(exc).__name__}: {exc}"))
    names = [p.name for p in paths]
    md = write_markdown(results, out / "report.md", mapping, names)
    return [md, *paths]


__all__ = ["Row", "Wave", "ScenarioResult", "rows_from", "unmapped_lines", "format_table",
           "format_detail", "write_outputs", "write_markdown", "write_csvs", "write_wave",
           "OUT_DIR"]
