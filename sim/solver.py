"""Modified Nodal Analysis solver with a mixed-signal event loop.

Unknowns are the node voltages (ground excluded) followed by the branch
currents that voltage sources and inductors declare. Each Newton iteration
re-assembles the dense system ``A x = b`` from every part's ``stamp(ctx)``.

Entry points: :class:`Circuit` (``add``, ``dc``, ``transient``, ``schedule``).
The part contract is in ``sim/parts/__init__.py`` and ``sim/INTERFACES.md``.
"""

from __future__ import annotations

import heapq
import itertools
from dataclasses import dataclass
from typing import Callable, Iterable

import numpy as np

from sim.parts import Part

#: Node names that all mean the reference node (0 V).
GROUND = frozenset({"0", "GND", "gnd"})


class ConvergenceError(RuntimeError):
    """Newton (or the transient step control) could not find a solution."""


@dataclass
class NewtonInfo:
    """How a Newton solve went."""
    iterations: int
    converged: bool
    max_dx: float
    worst: str  # name of the unknown with the largest last update


# ---------------------------------------------------------------------------
# Solutions
# ---------------------------------------------------------------------------
class Solution:
    """One solved point: node voltages and branch currents at time ``t``."""

    def __init__(self, ckt: "Circuit", x: np.ndarray, t: float = 0.0, dt: float = 0.0,
                 mode: str = "dc", method: str = "be", newton: NewtonInfo | None = None):
        self._ckt = ckt
        self.x = x
        self.t, self.dt, self.mode, self.method, self.newton = t, dt, mode, method, newton

    def v(self, node: str) -> float:
        """Voltage of ``node`` (0 for ground)."""
        k = self._ckt._node_index(node)
        return 0.0 if k < 0 else float(self.x[k])

    def vd(self, a: str, b: str) -> float:
        """V(a) - V(b)."""
        return self.v(a) - self.v(b)

    def i(self, part: "Part | str", k: int = 0) -> float:
        """Branch current ``k`` of ``part`` (from its node a through it to b)."""
        return float(self.x[self._ckt._branch_index(part, k)])

    def voltages(self) -> dict[str, float]:
        """Every node voltage as a dict."""
        return {n: float(self.x[k]) for n, k in self._ckt._nodes.items()}

    def __repr__(self) -> str:
        return f"Solution(t={self.t:.6g}, mode={self.mode})"


class Result:
    """Transient waveforms: ``t`` plus every unknown and recorded part current."""

    def __init__(self, ckt: "Circuit", t: list[float], xs: list[np.ndarray],
                 currents: dict[str, list], events: list[tuple[float, str]]):
        self._ckt = ckt
        self.t = np.asarray(t)
        self.X = np.vstack(xs) if xs else np.zeros((0, ckt._n))
        self._cur = {k: np.asarray(v, dtype=float) for k, v in currents.items()}
        self.events = events

    def v(self, node: str) -> np.ndarray:
        """Voltage waveform of ``node``."""
        k = self._ckt._node_index(node)
        return np.zeros_like(self.t) if k < 0 else self.X[:, k].copy()

    def vd(self, a: str, b: str) -> np.ndarray:
        return self.v(a) - self.v(b)

    def i(self, part: "Part | str", k: int = 0) -> np.ndarray:
        """Branch current waveform."""
        return self.X[:, self._ckt._branch_index(part, k)].copy()

    def current(self, part: "Part | str", terminal: int = 0) -> np.ndarray:
        """Recorded current into ``terminal`` of ``part`` (from ``currents()``)."""
        name = part.name if isinstance(part, Part) else part
        if name not in self._cur:
            raise KeyError(f"no recorded currents for {name!r}")
        return self._cur[name][:, terminal].copy()

    def at(self, t: float) -> Solution:
        """Solution at the recorded point nearest to ``t``."""
        k = int(np.argmin(np.abs(self.t - t)))
        return Solution(self._ckt, self.X[k].copy(), float(self.t[k]), mode="tran")

    @property
    def final(self) -> Solution:
        return self.at(float(self.t[-1]))


# ---------------------------------------------------------------------------
# Stamping context
# ---------------------------------------------------------------------------
class StampContext:
    """What a part sees in ``stamp``: the present iterate and stamping helpers."""

    def __init__(self, ckt: "Circuit", A: np.ndarray, b: np.ndarray, x: np.ndarray,
                 t: float, dt: float, mode: str, method: str, prev: Solution | None,
                 srcfact: float, gmin: float):
        self._ckt, self._A, self._b, self._x = ckt, A, b, x
        self.t, self.dt, self.mode, self.method = t, dt, mode, method
        self.prev, self.srcfact, self.gmin = prev, srcfact, gmin
        self.part: Part | None = None

    # ---- reading ----------------------------------------------------------
    def _idx(self, node: str) -> int:
        try:
            return self._ckt._node_index(node)
        except KeyError:
            who = self.part.name if self.part else "?"
            raise KeyError(f"part {who!r} stamps unknown node {node!r}") from None

    def v(self, node: str) -> float:
        k = self._idx(node)
        return 0.0 if k < 0 else float(self._x[k])

    def vd(self, a: str, b: str) -> float:
        return self.v(a) - self.v(b)

    def i(self, branch: int = 0) -> float:
        return float(self._x[self._ckt._branch_index(self.part, branch)])

    def v_prev(self, node: str) -> float:
        return 0.0 if self.prev is None else self.prev.v(node)

    # ---- writing ----------------------------------------------------------
    def add_conductance(self, a: str, b: str, g: float) -> None:
        """Conductance ``g`` (S) between nodes a and b."""
        ia, ib, A = self._idx(a), self._idx(b), self._A
        if ia >= 0:
            A[ia, ia] += g
        if ib >= 0:
            A[ib, ib] += g
        if ia >= 0 and ib >= 0:
            A[ia, ib] -= g
            A[ib, ia] -= g

    def add_current(self, a: str, b: str, i: float) -> None:
        """Current source: ``i`` amps from a, through the part, to b."""
        ia, ib = self._idx(a), self._idx(b)
        if ia >= 0:
            self._b[ia] -= i
        if ib >= 0:
            self._b[ib] += i

    def add_vccs(self, a: str, b: str, ca: str, cb: str, gm: float) -> None:
        """Current gm*(V(ca)-V(cb)) from a, through the part, to b."""
        ia, ib, ic, id_ = self._idx(a), self._idx(b), self._idx(ca), self._idx(cb)
        A = self._A
        for row, s in ((ia, 1.0), (ib, -1.0)):
            if row < 0:
                continue
            if ic >= 0:
                A[row, ic] += s * gm
            if id_ >= 0:
                A[row, id_] -= s * gm

    def add_vsource(self, a: str, b: str, v: float, branch: int = 0, r: float = 0.0) -> None:
        """Equation V(a) - V(b) - r*i = v*srcfact using this part's branch ``branch``."""
        k = self._ckt._branch_index(self.part, branch)
        ia, ib, A = self._idx(a), self._idx(b), self._A
        if ia >= 0:
            A[ia, k] += 1.0
            A[k, ia] += 1.0
        if ib >= 0:
            A[ib, k] -= 1.0
            A[k, ib] -= 1.0
        A[k, k] -= r
        self._b[k] += v * self.srcfact


# ---------------------------------------------------------------------------
# Circuit
# ---------------------------------------------------------------------------
class Circuit:
    """A set of parts on named nodes, with DC and transient analyses."""

    def __init__(self, gmin: float = 1e-12, abstol: float = 1e-9, vntol: float = 1e-6,
                 reltol: float = 1e-4, max_iter: int = 100, v_step_max: float = 0.5):
        self.gmin, self.abstol, self.vntol, self.reltol = gmin, abstol, vntol, reltol
        self.max_iter, self.v_step_max = max_iter, v_step_max
        self.parts: dict[str, Part] = {}
        self._events: list = []          # heap of (t, seq, fn, label)
        self._seq = itertools.count()
        self.log: list[tuple[float, str]] = []
        self._dirty = True

    # ---- building ---------------------------------------------------------
    def add(self, part: Part) -> Part:
        """Add a part (and its subparts); returns it."""
        if part.name in self.parts:
            raise ValueError(f"duplicate part name {part.name!r}")
        self.parts[part.name] = part
        part.circuit = self
        for sub in part.subparts():
            self.add(sub)
        self._dirty = True
        return part

    def extend(self, parts: Iterable[Part]) -> None:
        for p in parts:
            self.add(p)

    def __getitem__(self, name: str) -> Part:
        return self.parts[name]

    def __contains__(self, name: str) -> bool:
        return name in self.parts

    def schedule(self, t: float, fn: Callable[["Circuit", float], None], label: str = "") -> None:
        """Run ``fn(circuit, t)`` when the transient reaches time ``t`` (lands on it exactly)."""
        heapq.heappush(self._events, (float(t), next(self._seq), fn, label))

    def note(self, t: float, text: str) -> None:
        """Append to the event log (parts may call ``self.circuit.note``)."""
        self.log.append((float(t), text))

    # ---- indexing ---------------------------------------------------------
    def compile(self) -> None:
        """Number the nodes and branches. Called automatically when parts change."""
        self._nodes: dict[str, int] = {}
        for p in self.parts.values():
            for n in (*p.nodes, *p.internal):
                if n not in GROUND and n not in self._nodes:
                    self._nodes[n] = len(self._nodes)
        k = len(self._nodes)
        self._br: dict[str, int] = {}
        for p in self.parts.values():
            if p.branches:
                self._br[p.name] = k
                k += p.branches
        self._n = k
        self._names = list(self._nodes) + [f"I({n})[{j}]" for n, s in self._br.items()
                                           for j in range(self.parts[n].branches)]
        self._stamped = [p for p in self.parts.values() if not p.subparts()]
        self._nonlinear = any(p.nonlinear for p in self._stamped)
        self._behavioral = [p for p in self.parts.values() if hasattr(p, "sample")]
        self._bp_parts = [p for p in self.parts.values()
                          if type(p).next_breakpoint is not Part.next_breakpoint]
        self._dt_parts = [p for p in self.parts.values() if type(p).max_dt is not Part.max_dt]
        self._dirty = False

    def _ensure(self) -> None:
        if self._dirty:
            self.compile()

    def _node_index(self, node: str) -> int:
        if node in GROUND:
            return -1
        return self._nodes[node]

    def _branch_index(self, part: "Part | str", k: int) -> int:
        name = part.name if isinstance(part, Part) else part
        p = self.parts[name]
        if not 0 <= k < p.branches:
            raise IndexError(f"{name!r} has {p.branches} branches, asked for {k}")
        return self._br[name] + k

    @property
    def node_names(self) -> list[str]:
        self._ensure()
        return list(self._nodes)

    # ---- assembly + Newton -------------------------------------------------
    def _assemble(self, x, t, dt, mode, method, prev, srcfact, gmin):
        n = self._n
        A = np.zeros((n, n))
        b = np.zeros(n)
        ctx = StampContext(self, A, b, x, t, dt, mode, method, prev, srcfact, gmin)
        for p in self._stamped:
            ctx.part = p
            p.stamp(ctx)
        nn = len(self._nodes)
        A[np.arange(nn), np.arange(nn)] += gmin
        return A, b

    def _newton(self, x0, t, dt, mode, method, prev, srcfact=1.0, gmin=None):
        """Damped Newton-Raphson; returns (x, NewtonInfo)."""
        gmin = self.gmin if gmin is None else gmin
        nn = len(self._nodes)
        x = x0.copy()
        max_dx, worst = np.inf, ""
        for it in range(1, self.max_iter + 1):
            A, b = self._assemble(x, t, dt, mode, method, prev, srcfact, gmin)
            try:
                x_new = np.linalg.solve(A, b)
            except np.linalg.LinAlgError:
                raise ConvergenceError(
                    "singular MNA matrix: look for a voltage-source/inductor loop or a "
                    "branch with no path") from None
            if not np.all(np.isfinite(x_new)):
                return x, NewtonInfo(it, False, np.inf, "non-finite")
            dx = x_new - x
            if not self._nonlinear:
                return x_new, NewtonInfo(it, True, 0.0, "")
            kw = int(np.argmax(np.abs(dx)))
            max_dx, worst = float(abs(dx[kw])), self._names[kw]
            tol = np.empty_like(x)
            tol[:nn] = self.vntol
            tol[nn:] = self.abstol
            tol += self.reltol * np.maximum(np.abs(x), np.abs(x_new))
            vmax = float(np.max(np.abs(dx[:nn]))) if nn else 0.0
            damped = vmax > self.v_step_max
            if damped:
                dx *= self.v_step_max / vmax
            x = x + dx
            if not damped and it > 1 and np.all(np.abs(dx) <= tol):
                return x, NewtonInfo(it, True, max_dx, worst)
        return x, NewtonInfo(self.max_iter, False, max_dx, worst)

    # ---- DC operating point ------------------------------------------------
    def dc(self, t: float = 0.0, guess: np.ndarray | None = None) -> Solution:
        """DC operating point (capacitors open, inductors short, sources at time t).

        Tries plain Newton, then gmin stepping, then source stepping.
        """
        self._ensure()
        x0 = np.zeros(self._n) if guess is None else guess.copy()
        x, info = self._newton(x0, t, 0.0, "dc", "be", None)
        if not info.converged:
            x, info = self._gmin_stepping(x0, t)
        if not info.converged:
            x, info = self._source_stepping(x0, t)
        if not info.converged:
            raise ConvergenceError(f"DC operating point failed: {info}")
        return Solution(self, x, t, 0.0, "dc", "be", info)

    def _gmin_stepping(self, x0, t):
        x, info = x0, None
        for g in np.logspace(-2, np.log10(self.gmin), 12):
            x, info = self._newton(x, t, 0.0, "dc", "be", None, gmin=float(g))
            if not info.converged:
                return x, info
        return x, info

    def _source_stepping(self, x0, t):
        x, s, step, info = x0.copy(), 0.0, 0.1, None
        while s < 1.0:
            s_try = min(1.0, s + step)
            x_try, info = self._newton(x, t, 0.0, "dc", "be", None, srcfact=s_try)
            if info.converged:
                x, s, step = x_try, s_try, min(step * 2, 0.25)
            else:
                step /= 4
                if step < 1e-4:
                    return x, info
        return x, info

    # ---- transient -----------------------------------------------------------
    def transient(self, t_stop: float, dt: float, method: str = "trap", uic: bool = False,
                  adaptive: bool = True, dt_min: float = 1e-12, dt_max: float | None = None,
                  dv_max: float = 0.2, t_start: float = 0.0, record: bool = True,
                  max_steps: int = 5_000_000, stop=None) -> Result:
        """Run a transient from ``t_start`` to ``t_stop``.

        Args:
            dt: initial (and, with ``adaptive=False``, fixed) step.
            method: ``"trap"`` or ``"be"``; one BE step is always taken after a breakpoint.
            uic: start from 0 V and part initial conditions instead of the DC point.
            dv_max: largest node change per step before the step is cut (adaptive only).
            record: keep every point (False keeps only the first and last).
            stop: optional ``stop(t) -> bool`` checked after each accepted step;
                True ends the run early (the last point is recorded).
        """
        if method not in ("be", "trap"):
            raise ValueError("method must be 'be' or 'trap'")
        self._ensure()
        dt_max = dt_max if dt_max is not None else (max(dt, (t_stop - t_start) / 100)
                                                    if adaptive else dt)
        nn = len(self._nodes)
        if uic:
            sol = Solution(self, np.zeros(self._n), t_start, 0.0, "dc", "be",
                           NewtonInfo(0, True, 0.0, ""))
            for p in self.parts.values():
                p.init(None, True)
        else:
            sol = self.dc(t_start)
            for p in self.parts.values():
                p.init(sol, False)
            for p in self.parts.values():
                p.accept(sol)
        self.log = []
        rec_t, rec_x, rec_i = [], [], {}
        breaks: list[float] = [t_stop]
        t = t_start
        changed = self._react(t, sol, breaks)
        self._record(sol, rec_t, rec_x, rec_i)

        h, force_be, steps = dt, True, 0
        eps = 1e-15 + 1e-12 * abs(t_stop)
        while t < t_stop - eps:
            steps += 1
            if steps > max_steps:
                raise ConvergenceError(f"max_steps exceeded at t={t:.6g}")
            h = min(h, dt_max)
            for p in self._dt_parts:
                lim = p.max_dt(t)
                if lim:
                    h = min(h, lim)
            tb = self._next_break(t, breaks, eps)
            if t + h * 1.001 >= tb:
                h = tb - t
            mth = "be" if force_be else method
            last_dv = None
            while True:
                x, info = self._newton(sol.x, t + h, h, "tran", mth, sol)
                dv = float(np.max(np.abs(x[:nn] - sol.x[:nn]))) if nn else 0.0
                ok = info.converged
                if ok and adaptive and dv > dv_max and h > dt_min:
                    # Accept if halving no longer shrinks dV: the jump is instantaneous.
                    ok = last_dv is not None and dv > 0.8 * last_dv
                    last_dv = dv
                if ok:
                    break
                if not adaptive and info.converged:
                    break
                h /= 2
                if h < dt_min:
                    raise ConvergenceError(f"time step too small at t={t:.6g}: {info}")
            t = t + h
            sol = Solution(self, x, t, h, "tran", mth, info)
            for p in self.parts.values():
                p.accept(sol)
            changed = self._react(t, sol, breaks)
            done = stop is not None and stop(t)
            if record or done or t >= t_stop - eps:
                self._record(sol, rec_t, rec_x, rec_i)
            if done:
                break
            hit_break = abs(t - tb) <= eps
            force_be = changed or hit_break
            if changed:
                h = min(h, dt)
            elif adaptive and info.iterations <= 4 and dv < dv_max / 2:
                h = h * 1.5
        log = sorted(self.log)
        return Result(self, rec_t, rec_x, rec_i, log)

    def _next_break(self, t, breaks, eps):
        """Earliest breakpoint after t (events, part corners, sample() times, t_stop)."""
        while breaks and breaks[0] <= t + eps:
            heapq.heappop(breaks)
        tb = breaks[0] if breaks else np.inf
        if self._events:
            te = self._events[0][0]
            if te > t + eps:
                tb = min(tb, te)
        for p in self._bp_parts:
            nb = p.next_breakpoint(t)
            if nb is not None and nb > t + eps:
                tb = min(tb, nb)
        return tb

    def _react(self, t, sol, breaks) -> bool:
        """Run due events, then sample/update behavioral parts. True if anything changed."""
        changed = False
        eps = 1e-15 + 1e-12 * abs(t)
        while self._events and self._events[0][0] <= t + eps:
            te, _, fn, label = heapq.heappop(self._events)
            fn(self, t)
            self.note(t, label or getattr(fn, "__name__", "event"))
            changed = True
        for p in self._behavioral:
            nxt = p.sample(t, sol)
            if nxt is not None and nxt > t:
                heapq.heappush(breaks, float(nxt))
        for p in self._behavioral:
            if p.update(t):
                changed = True
        return changed

    def _record(self, sol, rec_t, rec_x, rec_i):
        rec_t.append(sol.t)
        rec_x.append(sol.x.copy())
        for p in self.parts.values():
            c = p.currents(sol)
            if c is not None:
                rec_i.setdefault(p.name, []).append(list(c))


__all__ = ["Circuit", "Solution", "Result", "StampContext", "NewtonInfo",
           "ConvergenceError", "GROUND"]
