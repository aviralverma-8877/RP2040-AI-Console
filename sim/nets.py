"""Nets as PCB copper: ``net_wire()`` stamps track and via resistance between pads.

Each schematic net becomes one node per pad instead of a single ideal node.
The copper between the pads comes from ``sim/data/pcb_nets.json`` (written by
``sim.pcb``): for a routed net that file holds the exact Kron-reduced
conductance network between the pad terminals, built from
``R = rho*L/(w*t)`` per track segment (35 um copper) and via barrel
resistance. A poured net (GND) gets a star of ``R_POUR/2`` from the net node
to every pad, so pad to pad is ``R_POUR``.

Node naming:

* the **hub pad** of the net (the power source pad for power nets, e.g.
  ``U4.3`` for ``+3V3``, otherwise the first terminal) *is* the net node,
  named with the plain net name, so parts and scenarios that use net names
  keep working;
* every other pad is ``f"{net}@{ref}.{pin}"``;
* ground pads of a poured GND are ``"GND@C1.2"`` etc. and hang off the
  solver ground through ``R_POUR/2``.

A net without PCB data (or with ``ideal=True``) stays one ideal node: every
pad maps to the net name. ``NetWire.drops(sol)`` returns each pad's voltage
drop from the hub, which is the "net returns its voltage drop" view.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from sim import DATA_DIR
from sim.parts import Part

PCB_JSON = DATA_DIR / "pcb_nets.json"
#: Ground aliases, same as ``sim.solver.GROUND``.
GROUND = frozenset({"0", "GND", "gnd"})
#: Default pour pad-to-pad resistance if the JSON meta has none (ohm).
R_POUR_DEFAULT = 1e-3


def pad_key(ref: str, pin: str) -> str:
    """PCB pad name ``"REF.PIN"`` as used in ``pcb_nets.json``."""
    return f"{ref}.{pin}"


def pad_node_name(net: str, pad: str) -> str:
    """Node name of a non-hub pad: ``"net@REF.PIN"``."""
    return f"{net}@{pad}"


class NetWire(Part):
    """Resistive copper network of one net between its pad nodes.

    Args:
        name: part name, conventionally ``f"net:{net}"``.
        net: net name.
        pad_nodes: ``{pad: node}`` for every pad on the net.
        G: conductance matrix (S) over ``terminals`` (Laplacian form: rows sum
            to zero). Pads not in ``terminals`` carry no copper.
        terminals: pad names in ``G`` order.
        hub: pad (or ``None`` for a pour star) whose node is the net node.
        star_r: for a pour: resistance from the net node to each pad.
    """

    def __init__(self, name: str, net: str, pad_nodes: dict[str, str],
                 G: np.ndarray | None = None, terminals: list[str] | None = None,
                 hub: str | None = None, star_r: float | None = None):
        nodes = [net] + [n for n in dict.fromkeys(pad_nodes.values()) if n != net]
        super().__init__(name, nodes)
        self.net, self.pad_nodes, self.hub, self.star_r = net, dict(pad_nodes), hub, star_r
        self.terminals = list(terminals or [])
        self.G = np.zeros((0, 0)) if G is None else np.asarray(G, dtype=float)
        # Merge terminals that share a node (e.g. pads tied ideally) into node space.
        self._node_list = list(self.nodes)
        idx = {n: k for k, n in enumerate(self._node_list)}
        m = len(self._node_list)
        Gn = np.zeros((m, m))
        if self.terminals:
            P = np.zeros((len(self.terminals), m))
            for i, pad in enumerate(self.terminals):
                P[i, idx[self.pad_nodes[pad]]] = 1.0
            Gn = P.T @ self.G @ P
        if star_r is not None:
            g = 1.0 / star_r
            for pad, node in self.pad_nodes.items():
                if node != net:
                    k = idx[node]
                    Gn[0, 0] += g; Gn[k, k] += g; Gn[0, k] -= g; Gn[k, 0] -= g
        self.Gn = Gn
        # off-diagonal pairs actually stamped (a < b, g > 0)
        iu = np.triu_indices(m, 1)
        g = -Gn[iu]
        keep = g > 0
        self._pairs = [(self._node_list[a], self._node_list[b], float(gg))
                       for a, b, gg in zip(iu[0][keep], iu[1][keep], g[keep])]

    # ---- solver side -------------------------------------------------------
    def stamp(self, ctx) -> None:
        for a, b, g in self._pairs:
            ctx.add_conductance(a, b, g)

    def _v(self, sol) -> np.ndarray:
        return np.array([sol.v(n) for n in self._node_list])

    def currents(self, sol):
        """Current (A) flowing from each node into the copper (sums to ~0)."""
        return list(self.Gn @ self._v(sol)) if len(self._node_list) > 1 else [0.0]

    # ---- results -------------------------------------------------------------
    def node_of(self, pad: str) -> str:
        return self.pad_nodes[pad]

    def drops(self, sol) -> dict[str, float]:
        """Voltage drop (V) from the net node to each pad: ``V(net) - V(pad)``."""
        v0 = sol.v(self.net)
        return {pad: v0 - sol.v(node) for pad, node in self.pad_nodes.items()}

    def pad_currents(self, sol) -> dict[str, float]:
        """Current (A) each pad node pushes into the copper (shared nodes summed)."""
        cur = dict(zip(self._node_list, self.currents(sol)))
        seen, out = set(), {}
        for pad, node in self.pad_nodes.items():
            out[pad] = 0.0 if node in seen else cur.get(node, 0.0)
            seen.add(node)
        return out

    def power(self, sol) -> float:
        """I^2 R dissipated in the copper (W)."""
        v = self._v(sol)
        return float(v @ self.Gn @ v)

    def worst(self, sol) -> tuple[str | None, float]:
        """Pad with the largest |drop| and that drop."""
        d = self.drops(sol)
        if not d:
            return None, 0.0
        pad = max(d, key=lambda p: abs(d[p]))
        return pad, d[pad]

    def report(self, sol) -> dict:
        pad, dv = self.worst(sol)
        return {"V": {n: sol.v(n) for n in self.nodes}, "I": self.pad_currents(sol),
                "P": self.power(sol), "worst_pad": pad, "worst_drop": dv}


def net_wire(net: str, pads: list[str], record: dict | None = None,
             r_pour: float = R_POUR_DEFAULT, unrouted: str = "open",
             warnings: list[str] | None = None) -> tuple[NetWire | None, dict[str, str]]:
    """Build the copper model of one net.

    Args:
        net: net name.
        pads: ``"REF.PIN"`` pads on the net (from the schematic).
        record: the net's entry in ``pcb_nets.json`` (``None`` = ideal node).
        r_pour: pad-to-pad resistance of a poured net.
        unrouted: what to do with a pad that has no copper path: ``"open"``
            (own node, really disconnected) or ``"ideal"`` (tied to the net node).
        warnings: list to append problems to.

    Returns:
        ``(wire, pad_nodes)``: the :class:`NetWire` part (``None`` when the
        net is ideal) and the node name of every pad.
    """
    warn = warnings if warnings is not None else []
    pads = list(dict.fromkeys(pads))
    ideal = {p: net for p in pads}
    if record is None or len(pads) < 2:
        return None, ideal
    pcb_pads = set(record.get("pads", []))
    missing = [p for p in pads if p not in pcb_pads]
    if missing:
        warn.append(f"{net}: pads {missing} not on the PCB; tied ideally")
    if record.get("pour"):
        if net in GROUND:
            nodes = {p: pad_node_name(net, p) for p in pads}
        else:
            nodes = {p: (net if k == 0 else pad_node_name(net, p)) for k, p in enumerate(pads)}
        for p in missing:
            nodes[p] = net
        if len(set(nodes.values())) < 2:
            return None, ideal
        return NetWire(f"net:{net}", net, nodes, star_r=r_pour / 2), nodes

    terms = list(record.get("terminals", []))
    net_list = record.get("network", [])
    hub_list = (record.get("star") or {}).get("hub") or terms[:1]
    hub = next((h for h in hub_list if h in terms and h in pads), None)
    if hub is None:
        hub = next((t for t in terms if t in pads), None)
    if hub is None or not net_list:
        if len(pads) > 1:
            warn.append(f"{net}: no routed copper between {len(pads)} pads; "
                        f"{'tied ideally' if unrouted == 'ideal' else 'left open'}")
        if unrouted == "ideal":
            return None, ideal
        return None, {p: (net if k == 0 else pad_node_name(net, p)) for k, p in enumerate(pads)}
    nodes = {}
    for p in pads:
        if p == hub or p in missing:
            nodes[p] = net
        elif p in terms:
            nodes[p] = pad_node_name(net, p)
        else:
            warn.append(f"{net}: pad {p} has no copper path; "
                        f"{'tied ideally' if unrouted == 'ideal' else 'left open'}")
            nodes[p] = net if unrouted == "ideal" else pad_node_name(net, p)
    k = {t: i for i, t in enumerate(terms)}
    G = np.zeros((len(terms), len(terms)))
    for a, b, r in net_list:
        if a in k and b in k and r and math.isfinite(r) and r > 0:
            i, j, g = k[a], k[b], 1.0 / r
            G[i, i] += g; G[j, j] += g; G[i, j] -= g; G[j, i] -= g
    used = [t for t in terms if t in nodes]
    sel = [k[t] for t in used]
    G = G[np.ix_(sel, sel)]
    return NetWire(f"net:{net}", net, nodes, G=G, terminals=used, hub=hub), nodes


# ---------------------------------------------------------------------------
# Whole-board net model
# ---------------------------------------------------------------------------
@dataclass
class NetModel:
    """Pad-to-node map and copper parts for every net of the board.

    Build with :meth:`from_board`. ``node(ref, pin)`` gives the node a part
    terminal must use; ``wires`` holds the :class:`NetWire` parts to add to
    the circuit.
    """
    pad_nodes: dict[str, str] = field(default_factory=dict)    # "REF.PIN" -> node
    pad_net: dict[str, str] = field(default_factory=dict)      # "REF.PIN" -> net
    wires: dict[str, NetWire] = field(default_factory=dict)    # net -> wire
    ideal: set[str] = field(default_factory=set)               # nets kept as one node
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def from_board(cls, board_nets: dict[str, list], pcb: dict | None = None,
                   copper: bool | set[str] = True, ideal_nets: set[str] = frozenset(),
                   unrouted: str = "open") -> "NetModel":
        """Build from ``board.nets`` (``{net: [(ref, pin), ...]}``) and ``pcb_nets.json``.

        Args:
            copper: True models every net from copper, False none, or a set of
                net names to model (all others ideal).
            ideal_nets: nets forced ideal even when ``copper`` is True.
        """
        m = cls()
        r_pour = (pcb or {}).get("meta", {}).get("r_pour_ohm", R_POUR_DEFAULT)
        recs = (pcb or {}).get("nets", {})
        for net, members in board_nets.items():
            pads = [pad_key(r, p) for r, p in members]
            for p in pads:
                m.pad_net[p] = net
            use = (copper is True or (isinstance(copper, (set, frozenset)) and net in copper)) \
                and net not in ideal_nets
            rec = recs.get(net) if use else None
            if use and rec is None and pcb is not None and len(pads) > 1:
                m.warnings.append(f"{net}: no PCB record; ideal node")
            wire, nodes = net_wire(net, pads, rec, r_pour, unrouted, m.warnings)
            m.pad_nodes.update(nodes)
            if wire is None:
                m.ideal.add(net)
            else:
                m.wires[net] = wire
        return m

    def node(self, ref: str, pin: str) -> str | None:
        """Node of pad ``ref.pin``, or None when the pin is on no net."""
        return self.pad_nodes.get(pad_key(ref, str(pin)))

    def net(self, ref: str, pin: str) -> str | None:
        return self.pad_net.get(pad_key(ref, str(pin)))

    def drops(self, sol, net: str) -> dict[str, float]:
        """Per-pad voltage drop on ``net`` (zeros for an ideal net)."""
        w = self.wires.get(net)
        if w is None or getattr(w, "circuit", None) is None:
            return {p: 0.0 for p, n in self.pad_net.items() if n == net}
        return w.drops(sol)

    def summary(self, sol, nets: list[str] | None = None, top: int = 10) -> list[dict]:
        """Worst pad drop and copper loss per net, largest drop first."""
        rows = []
        for net, w in self.wires.items():
            if nets is not None and net not in nets:
                continue
            if getattr(w, "circuit", None) is None:   # not added to a circuit
                continue
            pad, dv = w.worst(sol)
            rows.append({"net": net, "worst_pad": pad, "drop_V": dv, "P_W": w.power(sol)})
        rows.sort(key=lambda r: -abs(r["drop_V"]))
        return rows[:top] if top else rows


def load_pcb_nets(path: Path | str = PCB_JSON) -> dict | None:
    """Read ``pcb_nets.json``; None if it does not exist."""
    path = Path(path)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


__all__ = ["NetWire", "net_wire", "NetModel", "load_pcb_nets", "pad_key", "pad_node_name",
           "PCB_JSON"]
