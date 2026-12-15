"""PCB copper model: per-net track/via graphs and pad-to-pad resistance.

Reads the master ``rp2040-retro-console.kicad_pcb`` (read-only) and, for every
net, builds a resistive graph of its copper:

* track segment  R = rho * L / (w * t_cu)              (1 oz = 35 um copper)
* through via    R = rho * h / (pi * (d + t_pl) * t_pl) (1.6 mm board, 25 um plating)
* pads are ideal nodes (a pad shorts everything that touches it)

The graph Laplacian is Kron-reduced onto the pad terminals, which gives an
exact multi-terminal equivalent (a resistor between every pair of pads) that
the MNA solver can stamp with ``net_wire()``. Effective pad-to-pad resistances
and a star view (hub pad -> each pad) are derived from it.

Nets carried by a copper pour (GND here) are flagged and get a fixed low
pad-to-pad value (``R_POUR``) instead of a track solve.

CLI:  py -3.12 -m sim.pcb   -> writes sim/data/pcb_nets.json and prints a report.
"""
from __future__ import annotations

import json
import math
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# ---------------------------------------------------------------- constants
RHO_CU = 1.72e-8        # ohm*m, annealed copper at 20 C (IACS 100 %)
T_CU = 35e-6            # m, 1 oz outer-layer copper (JLCPCB default 2-layer)
T_PLATING = 25e-6       # m, via barrel plating (IPC-6012 class 2 avg ~20-25 um)
BOARD_H = 1.6e-3        # m, board thickness (setup/general thickness 1.6)
R_POUR = 1e-3           # ohm, fixed pad-to-pad value for poured nets (0.49 mohm/sq sheet, few squares)
PS_PER_MM = 5.9         # ps/mm, outer-layer microstrip, er_eff ~3.1 on FR4 (c/sqrt(er_eff))
TOL = 1e-3              # mm, coordinate coincidence tolerance
CU_LAYERS = ("F.Cu", "B.Cu")

REPO = Path(__file__).resolve().parents[1]
PCB_PATH = REPO / "rp2040-retro-console" / "rp2040-retro-console.kicad_pcb"
JSON_PATH = Path(__file__).resolve().parent / "data" / "pcb_nets.json"

# Power nets: net -> source terminals (shorted together, e.g. all USB-C VBUS pins
# meet in the plug). Loads are all other pads of the net.
POWER_SOURCES = {
    "Net-(F1-Pad1)": ["J1.A4", "J1.A9", "J1.B4", "J1.B9"],  # VBUS from USB-C into F1
    "+5V": ["F1.2"],                                        # after the 1.5 A PTC
    "+3V3": ["U4.3"],                                       # MCP1826S VOUT (SOT-223 pin 3)
    "+1V1": ["U1.45"],                                      # RP2040 VREG_VOUT
    "/VBUS1": ["F2.2"],                                     # USB-A J8 after 500 mA PTC
    "/VBUS2": ["F3.2"],                                     # USB-A J9 after 500 mA PTC
}
POWER_ALIASES = {"Net-(F1-Pad1)": "VBUS"}


# ---------------------------------------------------------------- s-expr
_TOK = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')


def parse_sexpr(text: str) -> list:
    """Parse KiCad s-expression text into nested lists of strings."""
    stack: list[list] = [[]]
    for tok in _TOK.findall(text):
        if tok == "(":
            stack.append([])
        elif tok == ")":
            node = stack.pop()
            stack[-1].append(node)
        else:
            stack[-1].append(tok[1:-1] if tok.startswith('"') else tok)
    return stack[0][0]


def _find(node, name):
    return [c for c in node if isinstance(c, list) and c and c[0] == name]


def _one(node, name):
    r = _find(node, name)
    return r[0] if r else None


def _net_of(node) -> str:
    """Net name; handles KiCad 10 ``(net "N")`` and older ``(net 3 "N")``."""
    n = _one(node, "net")
    return n[-1] if n and len(n) > 1 else ""


def _rot(x, y, deg):
    """KiCad footprint rotation (y axis points down)."""
    r = math.radians(deg)
    return x * math.cos(r) + y * math.sin(r), -x * math.sin(r) + y * math.cos(r)


# ---------------------------------------------------------------- items
@dataclass
class Segment:
    net: str
    layer: str
    width: float           # mm
    a: tuple[float, float]
    b: tuple[float, float]
    length: float          # mm (arc length for arcs)
    is_arc: bool = False


@dataclass
class Via:
    net: str
    at: tuple[float, float]
    size: float
    drill: float
    layers: tuple[str, ...]


@dataclass
class Pad:
    ref: str
    num: str
    net: str
    x: float
    y: float
    w: float
    h: float
    ang: float              # absolute pad angle, deg
    shape: str
    kind: str               # smd / thru_hole / np_thru_hole
    layers: tuple[str, ...]  # copper layers only

    @property
    def key(self) -> str:
        return f"{self.ref}.{self.num}"

    def contains(self, x: float, y: float, grow: float = 0.0) -> bool:
        """True if (x, y) lies on the pad, grown by ``grow`` mm."""
        lx, ly = _rot(x - self.x, y - self.y, -self.ang)
        if self.shape == "circle":
            return math.hypot(lx, ly) <= self.w / 2 + grow + TOL
        return abs(lx) <= self.w / 2 + grow + TOL and abs(ly) <= self.h / 2 + grow + TOL


@dataclass
class Board:
    segments: list[Segment] = field(default_factory=list)
    vias: list[Via] = field(default_factory=list)
    pads: list[Pad] = field(default_factory=list)
    zones: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))  # net -> layers
    thickness_mm: float = 1.6

    def nets(self) -> list[str]:
        names = {p.net for p in self.pads} | {s.net for s in self.segments} | {v.net for v in self.vias}
        return sorted(n for n in names if n)


def _arc_length(a, m, b) -> float:
    """Length of the circular arc through a, m, b (falls back to chord)."""
    ax, ay = a; bx, by = m; cx, cy = b
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return math.dist(a, b)
    ux = ((ax**2 + ay**2) * (by - cy) + (bx**2 + by**2) * (cy - ay) + (cx**2 + cy**2) * (ay - by)) / d
    uy = ((ax**2 + ay**2) * (cx - bx) + (bx**2 + by**2) * (ax - cx) + (cx**2 + cy**2) * (bx - ax)) / d
    r = math.hypot(ax - ux, ay - uy)
    ang = lambda p: math.atan2(p[1] - uy, p[0] - ux)
    t0, tm, t1 = ang(a), ang(m), ang(b)
    sweep = (t1 - t0) % (2 * math.pi)
    if (tm - t0) % (2 * math.pi) > sweep:      # mid point not on ccw sweep -> other way round
        sweep = 2 * math.pi - sweep
    return r * sweep


def load_board(path: Path | str = PCB_PATH) -> Board:
    """Parse a .kicad_pcb into segments, vias, pads and zone layers."""
    tree = parse_sexpr(Path(path).read_text(encoding="utf8"))
    bd = Board()
    gen = _one(tree, "general")
    if gen and _one(gen, "thickness"):
        bd.thickness_mm = float(_one(gen, "thickness")[1])
    xy = lambda n: (float(n[1]), float(n[2]))
    for s in _find(tree, "segment"):
        a, b = xy(_one(s, "start")), xy(_one(s, "end"))
        bd.segments.append(Segment(_net_of(s), _one(s, "layer")[1], float(_one(s, "width")[1]),
                                   a, b, math.dist(a, b)))
    for s in _find(tree, "arc"):
        a, m, b = xy(_one(s, "start")), xy(_one(s, "mid")), xy(_one(s, "end"))
        bd.segments.append(Segment(_net_of(s), _one(s, "layer")[1], float(_one(s, "width")[1]),
                                   a, b, _arc_length(a, m, b), True))
    for v in _find(tree, "via"):
        lay = tuple(_one(v, "layers")[1:]) if _one(v, "layers") else CU_LAYERS
        bd.vias.append(Via(_net_of(v), xy(_one(v, "at")), float(_one(v, "size")[1]),
                           float(_one(v, "drill")[1]), lay))
    for z in _find(tree, "zone"):
        net = _net_of(z)
        if not net or not _find(z, "filled_polygon"):
            continue
        lays = [_one(z, "layer")[1]] if _one(z, "layer") else list(_one(z, "layers")[1:])
        bd.zones[net].extend(lays)
    for fp in _find(tree, "footprint"):
        ref = next((p[2] for p in _find(fp, "property") if p[1] == "Reference"), "?")
        at = _one(fp, "at")
        fx, fy = float(at[1]), float(at[2])
        fa = float(at[3]) if len(at) > 3 else 0.0
        for p in _find(fp, "pad"):
            pa = _one(p, "at")
            dx, dy = _rot(float(pa[1]), float(pa[2]), fa)
            sz = _one(p, "size")
            lays = _one(p, "layers")[1:]
            cu = tuple(sorted({L for L in CU_LAYERS for l in lays if l in (L, "*.Cu")}))
            bd.pads.append(Pad(ref, p[1], _net_of(p), fx + dx, fy + dy, float(sz[1]), float(sz[2]),
                               float(pa[3]) if len(pa) > 3 else 0.0, p[3], p[2], cu))
    return bd


# ---------------------------------------------------------------- resistance formulas
def trace_resistance(length_mm: float, width_mm: float, t_cu: float = T_CU) -> float:
    """R = rho * L / (w * t) for a copper track, in ohms."""
    return RHO_CU * (length_mm * 1e-3) / (width_mm * 1e-3 * t_cu)


def via_resistance(drill_mm: float, h: float = BOARD_H, t_pl: float = T_PLATING) -> float:
    """Barrel resistance R = rho * h / (pi * (d + t) * t), in ohms."""
    return RHO_CU * h / (math.pi * (drill_mm * 1e-3 + t_pl) * t_pl)


# ---------------------------------------------------------------- graph
class _UF:
    def __init__(self):
        self.p: list[int] = []

    def add(self) -> int:
        self.p.append(len(self.p))
        return len(self.p) - 1

    def find(self, i: int) -> int:
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def union(self, a: int, b: int):
        self.p[self.find(a)] = self.find(b)


def _proj(p, a, b):
    """Return (t, distance) of point p projected on segment a-b, t clipped to [0, 1]."""
    ax, ay = a; bx, by = b
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return t, math.dist(p, (ax + t * dx, ay + t * dy))


@dataclass
class NetCopper:
    """Copper graph of one net, reduced onto its pad terminals."""
    name: str
    pads: list[str]
    segments: list[Segment]
    vias: list[Via]
    pour_layers: list[str]
    islands: list[list[str]]          # pad groups that are connected among themselves
    terminals: list[str]              # pads that touch copper of a multi-pad island
    g_red: np.ndarray                 # Kron-reduced conductance matrix (S), per terminal
    edges_len: dict = field(default_factory=dict)   # node graph for length queries
    node_of: dict = field(default_factory=dict)     # pad -> graph node

    @property
    def is_pour(self) -> bool:
        return bool(self.pour_layers)

    @property
    def routed(self) -> bool:
        """All pads joined by tracks (or by a pour)."""
        return self.is_pour or len(self.islands) <= 1

    def r_matrix(self) -> np.ndarray:
        """Effective pad-to-pad resistance matrix (ohm); inf between islands."""
        n = len(self.terminals)
        R = np.full((n, n), np.inf)
        if self.is_pour:
            R[:] = R_POUR
            np.fill_diagonal(R, 0.0)
            return R
        Gp = np.linalg.pinv(self.g_red, hermitian=True) if n else self.g_red
        comp = self._island_index()
        for i in range(n):
            for j in range(n):
                if comp[i] == comp[j]:
                    R[i, j] = max(0.0, Gp[i, i] + Gp[j, j] - 2 * Gp[i, j])
        return R

    def _island_index(self) -> list[int]:
        idx = {p: k for k, isl in enumerate(self.islands) for p in isl}
        return [idx.get(t, -1) for t in self.terminals]

    def resistance(self, a: str | list[str], b: str | list[str]) -> float:
        """Effective R between pad a and pad b; lists are shorted terminal groups."""
        A = [a] if isinstance(a, str) else list(a)
        B = [b] if isinstance(b, str) else list(b)
        if self.is_pour:
            return R_POUR
        idx = {t: i for i, t in enumerate(self.terminals)}
        if any(p not in idx for p in A + B):
            return math.inf
        comp = self._island_index()
        if len({comp[idx[p]] for p in A + B}) != 1:
            return math.inf
        # merge each group into one super-node and solve with B grounded
        groups = {idx[p]: 0 for p in A} | {idx[p]: 1 for p in B}
        others = [i for i in range(len(self.terminals)) if i not in groups and comp[i] == comp[idx[A[0]]]]
        order = [0, 1] + [2 + k for k in range(len(others))]
        m = len(order)
        G = np.zeros((m, m))
        rows = {i: groups[i] for i in groups} | {o: 2 + k for k, o in enumerate(others)}
        for i, ri in rows.items():
            for j, rj in rows.items():
                G[ri, rj] += self.g_red[i, j]
        keep = [0] + list(range(2, m))        # ground node 1 (group B)
        Gk = G[np.ix_(keep, keep)]
        rhs = np.zeros(len(keep)); rhs[0] = 1.0
        v = np.linalg.solve(Gk, rhs)
        return float(v[0])

    def star(self, hub: str | list[str]) -> dict[str, float]:
        """R from the hub (pad or shorted group) to every other terminal."""
        H = [hub] if isinstance(hub, str) else list(hub)
        return {t: self.resistance(H, t) for t in self.terminals if t not in H}

    def network(self, min_g: float = 0.0) -> list[tuple[str, str, float]]:
        """Exact pi-equivalent: resistor (a, b, R) for each off-diagonal of g_red."""
        out = []
        n = len(self.terminals)
        for i in range(n):
            for j in range(i + 1, n):
                g = -self.g_red[i, j]
                if g > min_g:
                    out.append((self.terminals[i], self.terminals[j], 1.0 / g))
        return out

    def path_length(self, a: str, b: str) -> tuple[float, int]:
        """Shortest routed copper length (mm) and via count from pad a to pad b."""
        import heapq
        if a not in self.node_of or b not in self.node_of:
            return math.inf, 0
        src, dst = self.node_of[a], self.node_of[b]
        dist = {src: (0.0, 0)}
        pq = [(0.0, 0, src)]
        while pq:
            d, nv, u = heapq.heappop(pq)
            if u == dst:
                return d, nv
            if d > dist[u][0]:
                continue
            for v, L, isvia in self.edges_len.get(u, ()):
                nd = d + L
                if nd < dist.get(v, (math.inf, 0))[0]:
                    dist[v] = (nd, nv + isvia)
                    heapq.heappush(pq, (nd, nv + isvia, v))
        return math.inf, 0

    def length_by_layer(self) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for s in self.segments:
            out[s.layer] += s.length
        return dict(out)


def build_net(board: Board, net: str) -> NetCopper:
    """Build the copper graph of ``net`` and Kron-reduce it onto its pads."""
    segs = [s for s in board.segments if s.net == net]
    vias = [v for v in board.vias if v.net == net]
    pads = [p for p in board.pads if p.net == net and p.layers]
    uf = _UF()
    node_at: dict[tuple, int] = {}

    def node(layer, pt):
        k = (layer, round(pt[0] / TOL), round(pt[1] / TOL))
        if k not in node_at:
            node_at[k] = uf.add()
        return node_at[k]

    pad_node: dict[str, int] = {}
    for p in pads:                               # pads with the same ref.num are one pin
        if p.key not in pad_node:
            pad_node[p.key] = uf.add()
    via_node = [{L: uf.add() for L in CU_LAYERS} for _ in vias]

    # split every track at points where other copper attaches mid-span
    edges: list[tuple[int, int, float, float, bool]] = []   # (n1, n2, R, length_mm, is_via)
    for s in segs:
        ts = {0.0, 1.0}
        if not s.is_arc:
            for o in segs:
                if o is s or o.layer != s.layer:
                    continue
                for e in (o.a, o.b):
                    t, d = _proj(e, s.a, s.b)
                    if d <= (s.width + o.width) / 4 + TOL:   # endpoint on this track's body
                        ts.add(t)
            for v in vias:
                if s.layer in v.layers or v.layers == CU_LAYERS:
                    t, d = _proj(v.at, s.a, s.b)
                    if d <= v.size / 2:
                        ts.add(t)
            for p in pads:
                if s.layer in p.layers:
                    t, _ = _proj((p.x, p.y), s.a, s.b)
                    pt = (s.a[0] + t * (s.b[0] - s.a[0]), s.a[1] + t * (s.b[1] - s.a[1]))
                    if p.contains(*pt, s.width / 2):
                        ts.add(t)
        ts = sorted(ts)
        pts = [(s.a[0] + t * (s.b[0] - s.a[0]), s.a[1] + t * (s.b[1] - s.a[1])) for t in ts]
        for (t0, p0), (t1, p1) in zip(zip(ts, pts), zip(ts[1:], pts[1:])):
            L = s.length * (t1 - t0)
            n0, n1 = node(s.layer, p0), node(s.layer, p1)
            if L < TOL:
                uf.union(n0, n1)
            else:
                edges.append((n0, n1, trace_resistance(L, s.width), L, False))

    # zero-ohm attachments: track points inside pads / via lands / near other endpoints
    keys = list(node_at.items())
    width_at: dict[int, float] = defaultdict(float)
    for s in segs:
        for e in (s.a, s.b):
            n = node(s.layer, e)
            width_at[n] = max(width_at[n], s.width)
    for (layer, kx, ky), n in keys:
        x, y = kx * TOL, ky * TOL
        w2 = width_at.get(n, 0.0) / 2
        for p in pads:
            if layer in p.layers and p.contains(x, y, w2):
                uf.union(n, pad_node[p.key])
        for v, vn in zip(vias, via_node):
            if math.dist((x, y), v.at) <= v.size / 2 + w2:
                uf.union(n, vn[layer])
    for i in range(len(keys)):                    # endpoints overlapping within track width
        (li, xi, yi), ni = keys[i]
        for j in range(i + 1, len(keys)):
            (lj, xj, yj), nj = keys[j]
            if li == lj and math.hypot(xi - xj, yi - yj) * TOL <= max(width_at.get(ni, 0), width_at.get(nj, 0)) / 2:
                uf.union(ni, nj)
    for p in pads:                                # vias placed in pads / TH pads on both layers
        for v, vn in zip(vias, via_node):
            for L in p.layers:
                if p.contains(v.at[0], v.at[1], v.size / 2):
                    uf.union(vn[L], pad_node[p.key])
    for v, vn in zip(vias, via_node):
        edges.append((vn["F.Cu"], vn["B.Cu"], via_resistance(v.drill), 0.0, True))

    # compress to union-find roots
    roots = sorted({uf.find(i) for i in range(len(uf.p))})
    ix = {r: k for k, r in enumerate(roots)}
    N = len(roots)
    G = np.zeros((N, N))
    adj: dict[int, list] = defaultdict(list)
    for a, b, R, L, isvia in edges:
        i, j = ix[uf.find(a)], ix[uf.find(b)]
        if i == j:
            continue
        g = 1.0 / R
        G[i, i] += g; G[j, j] += g; G[i, j] -= g; G[j, i] -= g
        adj[i].append((j, L, int(isvia))); adj[j].append((i, L, int(isvia)))
    pnode = {k: ix[uf.find(n)] for k, n in pad_node.items()}

    # islands of pads (graph components)
    comp = [-1] * N
    for s0 in range(N):
        if comp[s0] >= 0:
            continue
        comp[s0] = s0
        stack = [s0]
        while stack:
            u = stack.pop()
            for v, _, _ in adj[u]:
                if comp[v] < 0:
                    comp[v] = s0
                    stack.append(v)
    by_comp: dict[int, list[str]] = defaultdict(list)
    for k, n in pnode.items():
        by_comp[comp[n]].append(k)
    islands = sorted((sorted(v) for v in by_comp.values()), key=lambda v: (-len(v), v))
    terminals = sorted(pnode)
    g_red = _kron(G, [pnode[t] for t in terminals])
    return NetCopper(net, sorted(pad_node), segs, vias, list(board.zones.get(net, [])),
                     islands, terminals, g_red, adj, pnode)


def _kron(G: np.ndarray, term_nodes: list[int]) -> np.ndarray:
    """Kron reduction G_tt - G_ti G_ii^-1 G_it; several pads on one node share it."""
    n = len(term_nodes)
    uniq = sorted(set(term_nodes))
    inner = [i for i in range(G.shape[0]) if i not in set(uniq)]
    A = G[np.ix_(uniq, uniq)]
    if inner:
        B = G[np.ix_(uniq, inner)]
        D = G[np.ix_(inner, inner)]
        # floating inner components (no terminal) make D singular: lstsq handles them
        A = A - B @ np.linalg.lstsq(D, B.T, rcond=None)[0]
    pos = {u: k for k, u in enumerate(uniq)}
    # expand back to per-pad rows: pads sharing a node are tied by a tiny resistor
    out = np.zeros((n, n))
    first: dict[int, int] = {}
    for i, t in enumerate(term_nodes):
        first.setdefault(t, i)
    for i, ti in enumerate(term_nodes):
        for j, tj in enumerate(term_nodes):
            if first[ti] == i and first[tj] == j:
                out[i, j] = A[pos[ti], pos[tj]]
    g_tie = 1.0 / 1e-6                         # 1 uohm tie for pads on the same copper node
    for i, ti in enumerate(term_nodes):
        k = first[ti]
        if k != i:
            out[i, i] += g_tie; out[k, k] += g_tie; out[i, k] -= g_tie; out[k, i] -= g_tie
    return out


# ---------------------------------------------------------------- diff pairs
def _pair_partner(name: str) -> str | None:
    for a, b in (("_DP", "_DM"), ("-DP", "-DM"), ("_P", "_N"), ("DPU", "DMU")):
        if a in name:
            return name.replace(a, b)
    m = re.search(r"(USB\d?_)DP(_C)?", name)
    if m:
        return name.replace("DP", "DM", 1)
    return None


def _series_partner(board: Board, net: str, ref_prefix="R") -> tuple[str, str] | None:
    """If ``net`` has exactly one series resistor pad, return (other net, resistor ref)."""
    for p in board.pads:
        if p.net == net and p.ref.startswith(ref_prefix):
            other = [q for q in board.pads if q.ref == p.ref and q.num != p.num]
            if len(other) == 1 and other[0].net and other[0].net != net:
                return other[0].net, p.ref
    return None


def diff_pairs(board: Board, nets: dict[str, NetCopper]) -> dict:
    """Length and skew of every P/N (or DP/DM) net pair, plus full TMDS lanes."""
    out = {"pairs": {}, "tmds_lanes": {}}
    for n in sorted(nets):
        m = _pair_partner(n)
        if not m or m not in nets or m == n:
            continue
        P, N = nets[n], nets[m]
        lp, ln = sum(s.length for s in P.segments), sum(s.length for s in N.segments)
        out["pairs"][f"{n} / {m}"] = {
            "p": n, "n": m, "len_p_mm": round(lp, 3), "len_n_mm": round(ln, 3),
            "skew_mm": round(abs(lp - ln), 3), "skew_ps": round(abs(lp - ln) * PS_PER_MM, 1),
            "vias_p": len(P.vias), "vias_n": len(N.vias),
            "pads_p": P.pads, "pads_n": N.pads,
        }
    # TMDS lanes: GPIO net -> 270R -> /TMDS_x_P|N -> J2 (resistor body not counted)
    for lane in ("CK", "D0", "D1", "D2"):
        rec = {}
        for pol in ("P", "N"):
            tn = f"/TMDS_{lane}_{pol}"
            if tn not in nets:
                continue
            sp = _series_partner(board, tn)
            gn = sp[0] if sp else None
            lg = sum(s.length for s in nets[gn].segments) if gn in nets else 0.0
            lt = sum(s.length for s in nets[tn].segments)
            rec[pol] = {"gpio_net": gn, "resistor": sp[1] if sp else None, "tmds_net": tn,
                        "len_gpio_mm": round(lg, 3), "len_tmds_mm": round(lt, 3),
                        "len_total_mm": round(lg + lt, 3),
                        "vias": (len(nets[gn].vias) if gn in nets else 0) + len(nets[tn].vias)}
        if "P" in rec and "N" in rec:
            sk = abs(rec["P"]["len_total_mm"] - rec["N"]["len_total_mm"])
            rec["skew_mm"] = round(sk, 3)
            rec["skew_ps"] = round(sk * PS_PER_MM, 1)
        out["tmds_lanes"][lane] = rec
    totals = [r[p]["len_total_mm"] for r in out["tmds_lanes"].values() for p in ("P", "N") if p in r]
    if totals:
        out["tmds_intra_lane_max_mm"] = round(max(totals) - min(totals), 3)
    return out


# ---------------------------------------------------------------- power report
def power_report(nets: dict[str, NetCopper], amps: float = 1.0) -> dict:
    """Source -> load resistance and IR drop at ``amps`` for each power net."""
    out = {}
    for net, src in POWER_SOURCES.items():
        if net not in nets:
            continue
        nc = nets[net]
        loads = {k: v for k, v in nc.star(src).items() if k not in src}
        finite = {k: v for k, v in loads.items() if math.isfinite(v)}
        worst = max(finite, key=finite.get) if finite else None
        out[POWER_ALIASES.get(net, net)] = {
            "net": net, "source": src, "pour": nc.is_pour,
            "routed": nc.routed, "unreached": sorted(k for k, v in loads.items() if not math.isfinite(v)),
            "r_load_ohm": {k: round(v, 6) for k, v in sorted(finite.items())},
            "worst_load": worst,
            "r_worst_ohm": round(finite[worst], 6) if worst else None,
            "ir_drop_at_1A_V": round(finite[worst] * amps, 5) if worst else None,
            "min_width_mm": min((s.width for s in nc.segments), default=None),
        }
    return out


# ---------------------------------------------------------------- export
def analyze(path: Path | str = PCB_PATH) -> tuple[Board, dict[str, NetCopper]]:
    """Load the board and build every net's copper model."""
    board = load_board(path)
    return board, {n: build_net(board, n) for n in board.nets()}


def _fin(x: float):
    return round(float(x), 7) if math.isfinite(x) else None


def net_record(nc: NetCopper) -> dict:
    """JSON-friendly record of one net."""
    widths: dict[str, float] = defaultdict(float)
    for s in nc.segments:
        widths[f"{s.width:g}@{s.layer}"] += s.length
    rec = {
        "pads": nc.pads,
        "pour": nc.is_pour, "pour_layers": nc.pour_layers,
        "routed": nc.routed, "islands": nc.islands if len(nc.islands) > 1 else [],
        "n_segments": len(nc.segments), "n_vias": len(nc.vias),
        "length_mm": {k: round(v, 3) for k, v in nc.length_by_layer().items()},
        "total_length_mm": round(sum(s.length for s in nc.segments), 3),
        "width_length_mm": {k: round(v, 3) for k, v in sorted(widths.items())},
        "via_drills_mm": sorted({v.drill for v in nc.vias}),
        "segments": [[s.layer, s.width, round(s.length, 4), *s.a, *s.b] for s in nc.segments],
        "vias": [[*v.at, v.drill, v.size] for v in nc.vias],
    }
    if len(nc.terminals) >= 2:
        R = nc.r_matrix()
        rec["terminals"] = nc.terminals
        rec["r_matrix_ohm"] = [[_fin(x) for x in row] for row in R]
        hub = POWER_SOURCES.get(nc.name) or [nc.terminals[0]]
        rec["star"] = {"hub": hub, "r_ohm": {k: _fin(v) for k, v in nc.star(hub).items()}}
        if not nc.is_pour:
            rec["network"] = [[a, b, round(r, 7)] for a, b, r in nc.network(1e-9)]
    return rec


def build_json(path: Path | str = PCB_PATH) -> dict:
    board, nets = analyze(path)
    return {
        "meta": {
            "source": str(Path(path).relative_to(REPO)) if Path(path).is_relative_to(REPO) else str(path),
            "rho_ohm_m": RHO_CU, "t_cu_m": T_CU, "t_plating_m": T_PLATING,
            "board_thickness_mm": board.thickness_mm, "r_pour_ohm": R_POUR, "ps_per_mm": PS_PER_MM,
            "segment_formula": "R = rho*L/(w*t_cu)",
            "via_formula": "R = rho*h/(pi*(d+t_pl)*t_pl)",
            "network": "Kron-reduced pi-equivalent: resistor between each terminal pair",
            "segment_fields": ["layer", "width_mm", "length_mm", "x1", "y1", "x2", "y2"],
            "via_fields": ["x", "y", "drill_mm", "size_mm"],
        },
        "nets": {n: net_record(nc) for n, nc in nets.items()},
        "power": power_report(nets),
        "diff_pairs": diff_pairs(board, nets),
        "unrouted": sorted(n for n, nc in nets.items() if not nc.routed and len(nc.pads) > 1),
    }


def load_pcb_nets(path: Path | str = JSON_PATH) -> dict:
    """Read the exported pcb_nets.json (for the solver's net_wire())."""
    return json.loads(Path(path).read_text(encoding="utf8"))


def main(argv: list[str] | None = None) -> int:
    data = build_json()
    JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    JSON_PATH.write_text(json.dumps(data, indent=1), encoding="utf8")
    print(f"wrote {JSON_PATH.relative_to(REPO)} ({len(data['nets'])} nets)")
    print("\nPower nets (source -> worst load, IR drop at 1 A):")
    for k, r in data["power"].items():
        if r["worst_load"] is None:
            print(f"  {k:8s} no routed load"); continue
        print(f"  {k:8s} {'+'.join(r['source']):>16s} -> {r['worst_load']:8s} "
              f"R={r['r_worst_ohm'] * 1e3:7.2f} mohm  drop={r['ir_drop_at_1A_V'] * 1e3:6.1f} mV"
              f"  min w={r['min_width_mm']} mm" + ("" if r["routed"] else f"  UNREACHED {r['unreached']}"))
    dp = data["diff_pairs"]
    print("\nTMDS lanes (GPIO net + TMDS net, mm):")
    for lane, r in dp["tmds_lanes"].items():
        if "P" in r and "N" in r:
            print(f"  {lane}: P={r['P']['len_total_mm']:7.2f} N={r['N']['len_total_mm']:7.2f} "
                  f"skew={r['skew_mm']:.2f} mm ({r['skew_ps']} ps)")
    if "tmds_intra_lane_max_mm" in dp:
        print(f"  lane-to-lane spread: {dp['tmds_intra_lane_max_mm']} mm")
    print("\nOther pairs:")
    for k, r in dp["pairs"].items():
        if "TMDS" in k:
            continue
        print(f"  {k:36s} {r['len_p_mm']:7.2f} / {r['len_n_mm']:7.2f} mm  skew {r['skew_mm']:.2f} mm ({r['skew_ps']} ps)")
    if data["unrouted"]:
        print("\nNets with pads not joined by copper:", ", ".join(data["unrouted"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
