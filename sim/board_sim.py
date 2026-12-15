"""Assemble the whole board into one circuit.

``build_board()`` reads ``sim/data/board.json`` (components and nets) and
``sim/data/pcb_nets.json`` (copper), builds the pad nodes with
:class:`sim.nets.NetModel`, asks :mod:`sim.registry` for a model of every
component, and adds everything to a :class:`sim.solver.Circuit`.

Components with no model (the chips, until their modules register) are
listed in ``BoardSim.unmapped`` with a reason. Their pins are simply not
connected to anything in the circuit.

Smoke test (passive-only board, ideal 5 V on the USB-C plug and an ideal
3.3 V standing in for the LDO)::

    py -3.12 -m sim.board_sim
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field

from sim import BOARD_JSON
from sim.netlist import Board, load_board
from sim.nets import NetModel, load_pcb_nets, PCB_JSON
from sim.parts import Part
from sim.parts.passive import VSource
from sim.registry import REGISTRY, Mapped, Registry, Unmapped, ext_node, load_plugins
from sim.solver import Circuit, Solution


@dataclass
class BoardSim:
    """A built board: the circuit plus the mapping report.

    Attributes:
        board: the schematic connectivity (``sim.netlist.Board``).
        nets: pad-node map and copper parts (``sim.nets.NetModel``).
        circuit: the solver circuit with every mapped part and net wire.
        mapped: ``{ref: Mapped}``; ``unmapped``: list of :class:`Unmapped`.
        mechanical / interface: refs with no electrics / connectors.
        plugins: chip modules imported; ``plugin_errors``: failed imports.
    """
    board: Board
    nets: NetModel
    circuit: Circuit
    mapped: dict[str, Mapped] = field(default_factory=dict)
    unmapped: list[Unmapped] = field(default_factory=list)
    plugins: list[str] = field(default_factory=list)
    plugin_errors: dict[str, str] = field(default_factory=dict)

    # ---- lookups -------------------------------------------------------------
    def node(self, ref: str, pin) -> str:
        """Pad node of ``ref`` pin ``pin`` (raises if the pin is on no net)."""
        n = self.nets.node(ref, str(pin))
        if n is None:
            raise KeyError(f"{ref}.{pin} is on no net")
        return n

    def ext(self, ref: str, label: str) -> str:
        """External node of a connector, e.g. ``ext("J1", "VBUS")``."""
        return ext_node(ref, label)

    def parts_of(self, ref: str) -> list[Part]:
        return self.mapped[ref].parts if ref in self.mapped else []

    @property
    def mechanical(self) -> list[str]:
        return [r for r, m in self.mapped.items() if m.kind == "mechanical"]

    @property
    def interface(self) -> list[str]:
        return [r for r, m in self.mapped.items() if m.kind == "interface"]

    # ---- stimulus helpers ------------------------------------------------------
    def add(self, part: Part) -> Part:
        """Add an extra part (source, load, device model) to the circuit."""
        return self.circuit.add(part)

    def tie(self, node: str, v: float, name: str | None = None, r: float = 0.0) -> VSource:
        """Ideal (or ``r``-ohm) voltage source from ``node`` to ground."""
        return self.circuit.add(VSource(name or f"tie:{node}", node, "GND", v, r=r))

    def dc(self, **kw) -> Solution:
        return self.circuit.dc(**kw)

    # ---- reporting -------------------------------------------------------------
    def mapping_report(self) -> str:
        """Plain-text table of what was mapped and what was not."""
        lines = [f"mapped {len(self.mapped)} components "
                 f"({len(self.interface)} connectors, {len(self.mechanical)} mechanical), "
                 f"unmapped {len(self.unmapped)}"]
        by_model: dict[str, list[str]] = {}
        for r, m in self.mapped.items():
            by_model.setdefault(m.model, []).append(r)
        for model, refs in sorted(by_model.items()):
            lines.append(f"  {model:12s} {', '.join(refs)}")
        if self.unmapped:
            lines.append("UNMAPPED:")
            for u in self.unmapped:
                lines.append(f"  {u.ref:5s} {u.lib_id} value={u.value} mpn={u.mpn}: {u.reason}")
        for mod, err in self.plugin_errors.items():
            lines.append(f"PLUGIN ERROR {mod}: {err}")
        for w in self.nets.warnings:
            lines.append(f"NET WARNING {w}")
        return "\n".join(lines)


def build_board(board: Board | None = None, pcb: dict | None | bool = True,
                registry: Registry = REGISTRY, copper: bool | set[str] = True,
                ideal_nets: set[str] = frozenset(), plugins: bool = True,
                skip: set[str] = frozenset(), unrouted: str = "open",
                circuit: Circuit | None = None) -> BoardSim:
    """Build the full-board circuit.

    Args:
        board: connectivity (default: load ``sim/data/board.json``).
        pcb: ``pcb_nets.json`` dict; True loads the default file, None/False
            means no copper data (every net ideal).
        copper: model every net from copper (True), none (False) or a set.
        ideal_nets: nets forced to one ideal node.
        plugins: import ``sim.chips.*`` / ``sim.parts.*`` so chip models register.
        skip: refs to leave out (reported as unmapped, reason "skipped").
        unrouted: pads without copper: ``"open"`` or ``"ideal"``.
    """
    board = board if board is not None else load_board(BOARD_JSON)
    if pcb is True:
        pcb = load_pcb_nets(PCB_JSON)
    elif pcb is False:
        pcb = None
    nets = NetModel.from_board(board.nets, pcb, copper=copper if pcb else False,
                               ideal_nets=set(ideal_nets), unrouted=unrouted)
    loaded = load_plugins(registry) if plugins else []
    sim = BoardSim(board, nets, circuit or Circuit(), plugins=loaded,
                   plugin_errors=dict(registry.plugin_errors))
    for ref, comp in board.components.items():
        if ref in skip:
            sim.unmapped.append(Unmapped(ref, comp.lib_id, comp.value, comp.mpn, "skipped"))
            continue
        res = registry.build(comp, nets.node)
        if isinstance(res, Unmapped):
            sim.unmapped.append(res)
            continue
        sim.mapped[ref] = res
        for p in res.parts:
            sim.circuit.add(p)
    for wire in nets.wires.values():
        if _touched(sim.circuit, wire):
            sim.circuit.add(wire)
    return sim


def _touched(ckt: Circuit, wire) -> bool:
    """True if some part already uses a node of this net (skip copper nobody touches)."""
    used = getattr(ckt, "_board_nodes_cache", None)
    if used is None or used[0] != len(ckt.parts):
        nodes = set()
        for p in ckt.parts.values():
            nodes.update(p.nodes)
        used = (len(ckt.parts), nodes)
        ckt._board_nodes_cache = used
    return any(n in used[1] for n in wire.nodes)


def smoke_test(vbus: float = 5.0, v3v3: float | None = 3.3, verbose: bool = True) -> dict:
    """Build the board, put ``vbus`` on the USB-C plug and solve the DC point.

    ``v3v3`` ties an ideal source on the LDO output pad (U4 is a chip model
    owned elsewhere) so the 3.3 V pull-ups and LED see a rail. Returns a
    dict of key numbers.
    """
    sim = build_board()
    sim.tie(sim.ext("J1", "VBUS"), vbus, "VBUS_SRC")
    sim.add(VSource("J1_GND_RET", sim.ext("J1", "GND"), "GND", 0.0))
    if v3v3 is not None:
        sim.tie(sim.node("U4", "3"), v3v3, "LDO_STUB")
    op = sim.dc()
    out = {
        "n_nodes": len(sim.circuit.node_names),
        "n_parts": len(sim.circuit.parts),
        "unmapped": [u.ref for u in sim.unmapped],
        "+5V": op.v("+5V"),
        "VBUS_current": -op.i("VBUS_SRC"),
        "LDO_stub_current": -op.i("LDO_STUB") if v3v3 is not None else 0.0,
        "net_drops": sim.nets.summary(op, top=8),
    }
    if verbose:
        print(sim.mapping_report())
        print(f"\nDC op: {out['n_nodes']} nodes, {out['n_parts']} parts, "
              f"Newton {op.newton.iterations} it")
        print(f"  +5V = {out['+5V']:.4f} V, VBUS draw = {out['VBUS_current'] * 1e3:.3f} mA, "
              f"3V3 stub draw = {out['LDO_stub_current'] * 1e3:.3f} mA")
        for r in out["net_drops"]:
            print(f"  {r['net']:18s} worst pad {r['worst_pad']:8s} "
                  f"drop {r['drop_V'] * 1e6:9.3f} uV  loss {r['P_W'] * 1e6:8.3f} uW")
    return out


def main(argv: list[str] | None = None) -> int:
    smoke_test()
    return 0


if __name__ == "__main__":
    sys.exit(main())
