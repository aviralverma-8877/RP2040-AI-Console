"""Part contract for the MNA solver.

Every circuit element derives from :class:`Part`. A part declares its
terminals (``nodes``), any private nodes (``internal``) and how many extra
branch unknowns it needs (``branches``), then writes its equations into the
solver through ``stamp(ctx)``. See ``sim/INTERFACES.md`` for the full contract.
"""

from __future__ import annotations

from typing import Any, Sequence


class Part:
    """Base class for every element the solver can stamp.

    Attributes:
        name: unique part name (usually the reference designator).
        nodes: terminal node names; terminal ``k`` is ``nodes[k]``.
        internal: private node names, conventionally ``f"{name}.x"``.
        branches: number of extra MNA unknowns (branch currents).
        nonlinear: True when ``stamp`` depends on the present iterate.
    """

    branches: int = 0
    nonlinear: bool = False

    def __init__(self, name: str, nodes: Sequence[str]):
        self.name = str(name)
        self.nodes = tuple(str(n) for n in nodes)
        self.internal: tuple[str, ...] = ()

    # ---- required -------------------------------------------------------
    def stamp(self, ctx) -> None:
        """Add this part's (linearised) equations to the system."""
        raise NotImplementedError(f"{type(self).__name__}.stamp")

    # ---- optional hooks (defaults do nothing) -----------------------------
    def init(self, sol, uic: bool) -> None:
        """Set internal state before a transient (``sol`` is None when ``uic``)."""

    def accept(self, sol) -> None:
        """Commit state after an accepted time point."""

    def next_breakpoint(self, t: float) -> float | None:
        """Next time > t where this part's waveform has a corner."""
        return None

    def max_dt(self, t: float) -> float | None:
        """Largest step this part tolerates at time t."""
        return None

    def subparts(self) -> list["Part"]:
        """Child parts to flatten into the circuit (composite parts)."""
        return []

    def currents(self, sol) -> list[float] | None:
        """Current (A) flowing into each terminal, in ``nodes`` order.

        Default: a two-terminal part with one branch reports the branch current.
        """
        if self.branches >= 1 and len(self.nodes) == 2:
            i = sol.i(self, 0)
            return [i, -i]
        return None

    def report(self, sol) -> dict[str, Any]:
        """Terminal voltages, currents into each terminal and absorbed power."""
        cur = self.currents(sol)
        volts = {n: sol.v(n) for n in self.nodes}
        out: dict[str, Any] = {"V": volts, "I": None, "P": None}
        if cur is not None:
            amps: dict[str, float] = {}
            for n, i in zip(self.nodes, cur):
                amps[n] = amps.get(n, 0.0) + float(i)
            out["I"] = amps
            out["P"] = float(sum(sol.v(n) * i for n, i in zip(self.nodes, cur)))
        return out

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.name!r}, {self.nodes})"


class Behavioral(Part):
    """Marker base for event-driven chip models.

    Subclasses implement ``sample(t, sol)`` (read pins, return the next event
    time or None) and ``update(t)`` (apply new outputs, return True if any
    output changed). The base versions do nothing.
    """

    def sample(self, t: float, sol) -> float | None:
        return None

    def update(self, t: float) -> bool:
        return False


__all__ = ["Part", "Behavioral"]
