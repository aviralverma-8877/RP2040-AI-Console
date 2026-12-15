"""Schematic import for the board simulator.

Reads the KiCad 10 schematic (``rp2040-retro-console.kicad_sch``) directly and
builds the connectivity the simulator needs: every component with its pins and
the net on each pin, plus the nets as lists of ``(ref, pin)``.  This is the
importable refactor of the review scripts ``sch.py`` / ``sch_nets.py``
(same union-find over wires, junctions, labels and pins), without ``exec`` or
prints at import time.

It also reads KiCad's own exported netlist (``.net``) so the two can be
cross-checked, and writes ``sim/data/board.json``.

Regenerate the JSON and print the cross-check::

    py -3.12 -m sim.netlist            # writes sim/data/board.json
    py -3.12 -m sim.netlist --check    # cross-check only, no write

Net names follow KiCad: power symbols give the global name (``+3V3``, ``GND``),
local labels on the root sheet give ``/NAME``, unnamed nets get
``Net-(REF-PIN)`` and single-pin nets ``unconnected-(REF-PIN-PadN)``.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from sim import BOARD_JSON, NET_PATH, REPO_ROOT, SCH_PATH

# --------------------------------------------------------------------------
# S-expression helpers
# --------------------------------------------------------------------------

_TOKEN = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')


def parse_sexpr(text: str) -> list:
    """Parse KiCad S-expression text into nested lists of strings.

    Quoted atoms lose their quotes; the reader is iterative so deep files do
    not hit Python's recursion limit.
    """
    stack: list[list] = [[]]
    for tok in _TOKEN.findall(text):
        if tok == "(":
            stack.append([])
        elif tok == ")":
            done = stack.pop()
            stack[-1].append(done)
        elif tok.startswith('"'):
            stack[-1].append(tok[1:-1].replace('\\"', '"').replace("\\\\", "\\"))
        else:
            stack[-1].append(tok)
    if len(stack) != 1 or not stack[0]:
        raise ValueError("unbalanced S-expression")
    return stack[0][0]


def _find(node: list, name: str) -> list[list]:
    """Direct children of ``node`` whose head is ``name``."""
    return [c for c in node if isinstance(c, list) and c and c[0] == name]


def _one(node: list, name: str):
    """First direct child named ``name``, or None."""
    for c in node:
        if isinstance(c, list) and c and c[0] == name:
            return c
    return None


def _val(node: list, name: str, default=None):
    """``X`` from the first ``(name X ...)`` child."""
    c = _one(node, name)
    return c[1] if c is not None and len(c) > 1 else default


def _prop(node: list, key: str, default=None):
    """Value of ``(property "key" "value" ...)``."""
    for p in _find(node, "property"):
        if len(p) > 2 and p[1] == key:
            return p[2]
    return default


def _flag(node: list, name: str) -> bool:
    """True for ``(name yes)``, ``(name)`` or a bare ``name`` atom."""
    c = _one(node, name)
    if c is not None:
        return len(c) < 2 or c[1] == "yes"
    return any(x == name for x in node if isinstance(x, str))


def _load(path) -> list:
    with open(path, encoding="utf-8") as fh:
        return parse_sexpr(fh.read())


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

@dataclass
class Pin:
    """One symbol pin: number, name, electrical type and net."""
    number: str
    name: str
    type: str
    net: str | None = None
    no_connect: bool = False

    def to_dict(self) -> dict:
        d = {"name": self.name, "type": self.type, "net": self.net}
        if self.no_connect:
            d["no_connect"] = True
        return d


@dataclass
class Component:
    """A real (non power-symbol) schematic component."""
    ref: str
    lib_id: str
    value: str
    mpn: str | None
    footprint: str
    fields: dict = field(default_factory=dict)
    in_bom: bool = True
    on_board: bool = True
    dnp: bool = False
    pins: dict[str, Pin] = field(default_factory=dict)

    def net(self, pin: str) -> str | None:
        """Net name on pin number ``pin``."""
        return self.pins[str(pin)].net

    def pin_by_name(self, name: str) -> list[Pin]:
        """Pins whose name equals ``name`` (names can repeat, e.g. GND)."""
        return [p for p in self.pins.values() if p.name == name]

    def to_dict(self) -> dict:
        return {
            "lib_id": self.lib_id, "value": self.value, "mpn": self.mpn,
            "footprint": self.footprint, "fields": self.fields,
            "in_bom": self.in_bom, "on_board": self.on_board, "dnp": self.dnp,
            "pins": {n: p.to_dict() for n, p in _natsorted_items(self.pins)},
        }


@dataclass
class Board:
    """Connectivity of the whole board.

    Attributes:
        components: ``{ref: Component}`` for every real part (no #PWR/#FLG).
        nets: ``{net_name: [(ref, pin), ...]}``.
        net_info: per-net extras: ``labels`` (all names seen on it),
            ``power`` (driven by a power symbol), ``pwr_flag``, ``no_connect``.
        warnings: schematic oddities found while building the nets.
        source: path of the schematic, relative to the repo root.
        sha256: hash of the schematic text (to spot a stale board.json).
    """
    components: dict[str, Component] = field(default_factory=dict)
    nets: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    net_info: dict[str, dict] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    source: str = ""
    sha256: str = ""

    # ---- lookups -------------------------------------------------------
    def net_of(self, ref: str, pin) -> str | None:
        """Net on ``ref`` pin number ``pin``."""
        return self.components[ref].net(str(pin))

    def net_by_pin_name(self, ref: str, name: str) -> str | None:
        """Net on the (first) pin of ``ref`` named ``name``."""
        pins = self.components[ref].pin_by_name(name)
        return pins[0].net if pins else None

    def resolve_net(self, name: str) -> str:
        """Accept ``USB_SEL`` or ``/USB_SEL``; return the stored name."""
        if name in self.nets:
            return name
        if "/" + name in self.nets:
            return "/" + name
        raise KeyError(name)

    def members(self, net: str) -> list[tuple[str, str]]:
        """``(ref, pin)`` list of a net (name with or without leading /)."""
        return self.nets[self.resolve_net(net)]

    def refs_on(self, net: str) -> set[str]:
        """Set of refs that touch ``net``."""
        return {r for r, _ in self.members(net)}

    def by_prefix(self, prefix: str) -> list[Component]:
        """Components whose ref starts with ``prefix`` (e.g. ``"R"``)."""
        return [c for r, c in _natsorted_items(self.components)
                if re.match(re.escape(prefix) + r"\d", r)]

    # ---- (de)serialisation ---------------------------------------------
    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "sha256": self.sha256,
            "components": {r: c.to_dict()
                           for r, c in _natsorted_items(self.components)},
            "nets": {n: [list(m) for m in self.nets[n]]
                     for n in sorted(self.nets, key=_natkey)},
            "net_info": {n: self.net_info[n]
                         for n in sorted(self.net_info, key=_natkey)},
            "warnings": self.warnings,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Board":
        comps = {}
        for ref, c in d["components"].items():
            pins = {n: Pin(n, p["name"], p["type"], p["net"],
                           p.get("no_connect", False))
                    for n, p in c["pins"].items()}
            comps[ref] = Component(ref, c["lib_id"], c["value"], c["mpn"],
                                   c["footprint"], c.get("fields", {}),
                                   c["in_bom"], c["on_board"], c["dnp"], pins)
        nets = {n: [tuple(m) for m in ms] for n, ms in d["nets"].items()}
        return cls(comps, nets, d.get("net_info", {}), d.get("warnings", []),
                   d.get("source", ""), d.get("sha256", ""))


def _natkey(s: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def _natsorted_items(d: dict):
    return sorted(d.items(), key=lambda kv: _natkey(kv[0]))


# --------------------------------------------------------------------------
# Schematic geometry
# --------------------------------------------------------------------------

def _key(x: float, y: float) -> tuple[float, float]:
    """Grid point key (0.01 mm) used for connectivity."""
    return (round(x, 2), round(y, 2))


def _lib_pins(lib: list) -> list[dict]:
    """Pins of an embedded lib symbol with their unit and body style.

    Sub-symbols are named ``<name>_<unit>_<style>``; unit/style 0 means
    common to all.
    """
    out = []

    def walk(node, unit, style):
        for c in node:
            if not (isinstance(c, list) and c):
                continue
            if c[0] == "symbol":
                m = re.search(r"_(\d+)_(\d+)$", c[1])
                walk(c, int(m.group(1)) if m else 0, int(m.group(2)) if m else 0)
            elif c[0] == "pin":
                at = _one(c, "at")
                name = _one(c, "name")
                out.append({
                    "type": c[1], "number": _val(c, "number"),
                    "name": name[1] if name else "",
                    "x": float(at[1]), "y": float(at[2]),
                    "unit": unit, "style": style,
                })
    walk(lib, 0, 0)
    return out


def _place(px: float, py: float, X: float, Y: float, angle: float,
           mirror: str) -> tuple[float, float]:
    """Library pin position -> sheet position.

    Library coordinates are Y-up, sheet coordinates Y-down.  KiCad applies
    the mirror after the rotation; the order only matters for the three
    mirrored symbols and is verified by the .net cross-check.
    """
    a = math.radians(angle)
    xr = px * math.cos(a) - py * math.sin(a)
    yr = px * math.sin(a) + py * math.cos(a)
    if mirror == "x":
        yr = -yr
    elif mirror == "y":
        xr = -xr
    return _key(X + xr, Y - yr)


def _on_segment(p, a, b, tol=1e-3) -> bool:
    (x, y), (x1, y1), (x2, y2) = p, a, b
    if abs((x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)) > tol:
        return False
    return (min(x1, x2) - tol <= x <= max(x1, x2) + tol
            and min(y1, y2) - tol <= y <= max(y1, y2) + tol)


class _UnionFind:
    def __init__(self):
        self.parent: dict = {}

    def find(self, a):
        self.parent.setdefault(a, a)
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def union(self, a, b):
        self.parent[self.find(a)] = self.find(b)


# --------------------------------------------------------------------------
# Net naming (KiCad conventions)
# --------------------------------------------------------------------------

def _escape(s: str) -> str:
    return s.replace("/", "{slash}")


def _shown_name(name: str) -> str:
    return "" if name in ("", "~") else name


def _pin_net_name(ref: str, pin: Pin, duplicate_name: bool,
                  unconnected: bool) -> str:
    """KiCad's default net name for a net driven by ``pin``."""
    name = _shown_name(pin.name)
    head = "unconnected-(" if unconnected else "Net-("
    s = head + _escape(ref)
    if unconnected or duplicate_name:
        if name:
            s += "-" + _escape(name)
        return s + "-Pad" + _escape(pin.number) + ")"
    if name and name != pin.number:
        return s + "-" + _escape(name) + ")"
    return s + "-Pad" + _escape(pin.number) + ")"


# Driver priority for named items (higher wins), as in KiCad.
_PRIO = {"local": 1, "power": 2, "global": 3}


# --------------------------------------------------------------------------
# Schematic loader
# --------------------------------------------------------------------------

def load_schematic(path=SCH_PATH) -> Board:
    """Build a :class:`Board` from a single-sheet KiCad schematic.

    Connectivity: wire endpoints are joined; any wire end, pin, label or
    junction lying on a wire joins it; labels with the same text join;
    power symbols join by their value (``PWR_FLAG`` only marks the net).
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    tree = parse_sexpr(text)
    if _find(tree, "sheet"):
        raise NotImplementedError("hierarchical sheets are not supported")

    libs = {l[1]: l for l in _find(_one(tree, "lib_symbols"), "symbol")}
    lib_pins = {k: _lib_pins(v) for k, v in libs.items()}
    uf = _UnionFind()
    board = Board(source=_rel(path), sha256=hashlib.sha256(text.encode()).hexdigest())

    # ---- symbols -> placed pins ---------------------------------------
    placed = []          # (point, ref or None, Pin or None, power_name, is_flag)
    for sym in _find(tree, "symbol"):
        lib_id = _val(sym, "lib_id")
        at = _one(sym, "at")
        X, Y = float(at[1]), float(at[2])
        ang = float(at[3]) if len(at) > 3 else 0.0
        mirror = _val(sym, "mirror", "")
        unit = int(_val(sym, "unit", 1))
        style = int(_val(sym, "body_style", _val(sym, "convert", 1)))
        ref = _prop(sym, "Reference")
        val = _prop(sym, "Value", "")
        lib = libs[lib_id]
        is_power = _one(lib, "power") is not None or lib_id.startswith("power:")
        is_flag = is_power and val == "PWR_FLAG"

        comp = None
        if not is_power:
            comp = board.components.get(ref)
            if comp is None:
                fields = {p[1]: p[2] for p in _find(sym, "property")
                          if p[1] not in ("Reference", "Value", "Footprint")
                          and len(p) > 2 and p[2] != ""}
                comp = Component(
                    ref=ref, lib_id=lib_id, value=val,
                    mpn=_prop(sym, "MPN"), footprint=_prop(sym, "Footprint", ""),
                    fields=fields, in_bom=_flag(sym, "in_bom"),
                    on_board=_flag(sym, "on_board"), dnp=_flag(sym, "dnp"))
                board.components[ref] = comp

        for lp in lib_pins[lib_id]:
            if lp["unit"] not in (0, unit) or lp["style"] not in (0, style):
                continue
            pt = _place(lp["x"], lp["y"], X, Y, ang, mirror)
            uf.find(pt)
            if is_power:
                placed.append((pt, None, None, None if is_flag else val, is_flag))
            else:
                pin = Pin(lp["number"], lp["name"], lp["type"])
                comp.pins[pin.number] = pin
                placed.append((pt, ref, pin, None, False))

    # ---- wires, junctions, labels, no-connects -------------------------
    wires = []
    for w in _find(tree, "wire"):
        pts = [_key(float(q[1]), float(q[2])) for q in _find(_one(w, "pts"), "xy")]
        for a, b in zip(pts, pts[1:]):
            wires.append((a, b))
            uf.union(a, b)

    def at_of(n):
        a = _one(n, "at")
        return _key(float(a[1]), float(a[2]))

    labels = []      # (name, kind, point)
    for kind, tag in (("local", "label"), ("global", "global_label"),
                      ("local", "hierarchical_label")):
        for lab in _find(tree, tag):
            labels.append((lab[1], kind, at_of(lab)))
    junctions = [at_of(j) for j in _find(tree, "junction")]
    ncs = [at_of(n) for n in _find(tree, "no_connect")]

    points = {p for w in wires for p in w}
    points |= {p[0] for p in placed} | {l[2] for l in labels} | set(junctions)
    for p in points:
        for a, b in wires:
            if _on_segment(p, a, b):
                uf.union(p, a)

    for name, kind, pt in labels:
        uf.union(pt, ("LABEL" if kind == "local" else "GLOBAL", name))
    for pt, _r, _p, pname, _f in placed:
        if pname:
            uf.union(pt, ("POWER", pname))

    _name_nets(board, uf, placed, labels, ncs, wires)
    return board


def _name_nets(board: Board, uf: _UnionFind, placed, labels, ncs, wires):
    """Group pins by union-find root, name each net and fill board.nets."""
    groups = collections.defaultdict(lambda: {"pins": [], "names": [],
                                              "flag": False})
    for pt, ref, pin, pname, is_flag in placed:
        g = groups[uf.find(pt)]
        if pin is not None:
            g["pins"].append((ref, pin))
        if pname:
            g["names"].append((_PRIO["power"], pname))
        if is_flag:
            g["flag"] = True
    for name, kind, pt in labels:
        g = groups[uf.find(pt)]
        g["names"].append((_PRIO[kind], "/" + name if kind == "local" else name))

    nc_set = set(ncs)
    pins_at = collections.defaultdict(list)
    for pt, ref, pin, _n, _f in placed:
        if pin is not None:
            pins_at[pt].append((ref, pin))
    for pt in ncs:
        on = pins_at.get(pt, [])
        if not on:
            board.warnings.append(f"no-connect flag at {pt} is not on a pin")
        for ref, pin in on:
            pin.no_connect = True
        if any(pt in w or _on_segment(pt, *w) for w in wires):
            board.warnings.append(f"no-connect flag at {pt} touches a wire")

    for g in groups.values():
        if not g["pins"]:
            continue
        if g["names"]:
            best = max(p for p, _ in g["names"])
            cands = sorted({n for p, n in g["names"] if p == best}, key=_natkey)
            name = cands[0]
            if len(cands) > 1:
                board.warnings.append(f"net has several names {cands}; using {name}")
        else:
            name = _default_name(board, g["pins"])
        if name in board.nets:          # two islands, same derived name
            board.warnings.append(f"duplicate net name {name}")
            name += "_" + str(len(board.nets))
        members = sorted(((r, p.number) for r, p in g["pins"]),
                         key=lambda m: (_natkey(m[0]), _natkey(m[1])))
        board.nets[name] = members
        board.net_info[name] = {
            "labels": sorted({n for _, n in g["names"]}, key=_natkey),
            "power": any(p == _PRIO["power"] for p, _ in g["names"]),
            "pwr_flag": g["flag"],
            "no_connect": all(p.no_connect for _, p in g["pins"]),
        }
        for r, p in g["pins"]:
            p.net = name
        if len(g["pins"]) == 1 and not g["names"]:
            r, p = g["pins"][0]
            if not p.no_connect and p.type != "no_connect":
                board.warnings.append(f"{r}.{p.number} ({p.name}) is unconnected "
                                      "and has no no-connect flag")
        if len(g["pins"]) > 1 and any(p.no_connect for _, p in g["pins"]):
            board.warnings.append(f"no-connect pin is wired on net {name}")


def _default_name(board: Board, pins) -> str:
    """Name an unlabelled net the way KiCad does (best-effort).

    KiCad prefers a pin whose name gives ``Net-(REF-NAME)`` over one that
    falls back to a pad number (``-PadN``), then the lowest name.  This rule
    reproduces every unnamed net in the exported .net.
    """
    unconnected = len(pins) == 1

    def cand(rp):
        ref, pin = rp
        comp = board.components[ref]
        dup = sum(1 for q in comp.pins.values()
                  if _shown_name(q.name) and q.name == pin.name) > 1
        return _pin_net_name(ref, pin, dup, unconnected)

    names = [cand(rp) for rp in pins]
    return min(names, key=lambda n: ("-Pad" in n, n))


def _rel(path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path)


# --------------------------------------------------------------------------
# KiCad .net reader and cross-check
# --------------------------------------------------------------------------

def load_kicad_netlist(path=NET_PATH) -> dict:
    """Read a KiCad S-expression netlist export.

    Returns ``{"date", "components": {ref: {value, footprint, mpn}},
    "nets": {name: [(ref, pin, pinfunction, pintype)]}}``.
    """
    tree = _load(path)
    design = _one(tree, "design")
    comps = {}
    for c in _find(_one(tree, "components"), "comp"):
        fields = {}
        f_node = _one(c, "fields")
        if f_node is not None:
            for f in _find(f_node, "field"):
                nm = _val(f, "name")
                vals = [x for x in f[1:] if isinstance(x, str)]
                fields[nm] = vals[0] if vals else ""
        comps[_val(c, "ref")] = {"value": _val(c, "value"),
                                 "footprint": _val(c, "footprint", ""),
                                 "mpn": fields.get("MPN")}
    nets = {}
    for n in _find(_one(tree, "nets"), "net"):
        nets[_val(n, "name")] = [
            (_val(nd, "ref"), _val(nd, "pin"), _val(nd, "pinfunction", ""),
             _val(nd, "pintype", "")) for nd in _find(n, "node")]
    return {"date": _val(design, "date") if design else None,
            "components": comps, "nets": nets}


def cross_check(board: Board, kicad: dict) -> list[str]:
    """Compare ``board`` with a KiCad netlist; return mismatch messages.

    Checks the component set, value/footprint/MPN, net membership (by the
    set of pins, so differently-named but identical nets are reported as a
    rename), and pin types.
    """
    out = []
    kc, bc = kicad["components"], board.components
    for r in sorted(set(kc) - set(bc), key=_natkey):
        out.append(f"component {r} only in .net")
    for r in sorted(set(bc) - set(kc), key=_natkey):
        out.append(f"component {r} only in schematic")
    for r in sorted(set(kc) & set(bc), key=_natkey):
        for attr in ("value", "footprint", "mpn"):
            a, b = getattr(bc[r], attr), kc[r][attr]
            if (a or "") != (b or ""):
                out.append(f"{r} {attr}: schematic {a!r} vs .net {b!r}")

    pin_net = {(r, p): n for n, ms in board.nets.items() for r, p in ms}
    knet_of = {}
    for kname, nodes in kicad["nets"].items():
        kset = {(r, p) for r, p, _f, _t in nodes}
        for m in kset:
            knet_of[m] = kname
        bnames = {pin_net.get(m) for m in kset}
        bnames.discard(None)
        missing = sorted(m for m in kset if m not in pin_net)
        if missing:
            out.append(f"net {kname}: pins not in schematic {missing}")
        if len(bnames) > 1:
            out.append(f"net {kname} is split in the schematic into {sorted(bnames)}")
            continue
        if not bnames:
            continue
        bname = bnames.pop()
        bset = set(board.nets[bname])
        if bset != kset:
            extra = sorted(bset - kset)
            out.append(f"net {kname} / {bname}: schematic has extra pins {extra}"
                       if extra else f"net {kname} / {bname}: differs")
        elif bname != kname:
            out.append(f"net renamed: .net {kname!r} vs schematic {bname!r}")
        for r, p, _f, t in nodes:
            pin = bc.get(r) and bc[r].pins.get(p)
            if pin and t and t != pin.type and not t.endswith("+no_connect"):
                out.append(f"{r}.{p} pin type: schematic {pin.type} vs .net {t}")
    for m in sorted(set(pin_net) - set(knet_of)):
        out.append(f"pin {m[0]}.{m[1]} on {pin_net[m]} is not in the .net")
    return out


# --------------------------------------------------------------------------
# JSON I/O and CLI
# --------------------------------------------------------------------------

def write_board_json(board: Board, path=BOARD_JSON) -> Path:
    """Write ``board`` as JSON (LF, sorted, stable for diffs)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(board.to_dict(), fh, indent=1)
        fh.write("\n")
    return path


def load_board(path=BOARD_JSON) -> Board:
    """Load the cached ``board.json`` (regenerate with ``-m sim.netlist``)."""
    with open(path, encoding="utf-8") as fh:
        return Board.from_dict(json.load(fh))


def main(argv=None) -> int:
    """CLI: regenerate board.json and print the .net cross-check."""
    ap = argparse.ArgumentParser(prog="python -m sim.netlist",
                                 description=__doc__.split("\n\n")[0])
    ap.add_argument("--sch", default=str(SCH_PATH))
    ap.add_argument("--net", default=str(NET_PATH))
    ap.add_argument("--out", default=str(BOARD_JSON))
    ap.add_argument("--check", action="store_true",
                    help="cross-check only, do not write the JSON")
    args = ap.parse_args(argv)

    board = load_schematic(args.sch)
    n_pins = sum(len(c.pins) for c in board.components.values())
    print(f"{len(board.components)} components, {n_pins} pins, "
          f"{len(board.nets)} nets from {board.source}")
    for w in board.warnings:
        print("  warning:", w)
    if Path(args.net).exists():
        kicad = load_kicad_netlist(args.net)
        diffs = cross_check(board, kicad)
        print(f"cross-check vs {Path(args.net).name} (exported {kicad['date']}): "
              f"{len(diffs)} mismatch(es)")
        for d in diffs:
            print("  ", d)
    if not args.check:
        print("wrote", write_board_json(board, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
