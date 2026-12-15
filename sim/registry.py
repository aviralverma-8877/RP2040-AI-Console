"""Part registry: map board.json components to simulator part models.

Each schematic component (``sim.netlist.Component``: ``lib_id``, ``value``,
``mpn``, pins) is matched against registered *factories*. A factory builds
one or more :class:`sim.parts.Part` objects on the pad nodes it is given::

    from sim.registry import register

    @register(mpn="FSUSB42MUX", name="fsusb42", priority=10)
    def make_fsusb42(b):            # b is a Binding
        return Fsusb42(b.ref, sel=b.node("8"), ...)   # Part or list of Parts

Matching criteria (all given ones must match): ``lib_id`` (exact, or a
prefix ending in ``*``; a tuple means any of them), ``mpn`` (prefix match, tolerates packaging
suffixes), ``value`` (regex), ``ref_prefix`` and ``match`` (any predicate on
the component). The highest ``priority`` wins, then the most specific entry.

Chip modules (``sim.chips.*``, ``sim.parts.power`` ...) register themselves
when imported; :func:`load_plugins` imports every such module that exists.
Anything not matched is returned as :class:`Unmapped` with a reason, never
silently skipped. Passive parts are registered here at import.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
from dataclasses import dataclass, field
from typing import Callable

from sim import params
from sim.parts import Part
from sim.parts import passive as pv

#: Nominal voltage of the board's rails (for MLCC DC-bias derating).
NET_NOMINAL = {"+5V": 5.0, "+3V3": 3.3, "+1V1": 1.1, "/VD18": 1.8, "/VBUS1": 5.0,
               "/VBUS2": 5.0, "Net-(F1-Pad1)": 5.0}

_SI = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3,
       "M": 1e6, "G": 1e9, "R": 1.0, "": 1.0}


def parse_value(text: str) -> float:
    """Parse a schematic value: ``"10k"``, ``"4k7"``, ``"15pF"``, ``"2.7k 1%"``, ``"1.5A"``."""
    s = str(text).strip().split()[0] if str(text).strip() else ""
    m = re.fullmatch(r"(\d+)([pnuµmkKMGR])(\d+)\w*", s)          # 4k7 / 2R2
    if m:
        return float(f"{m.group(1)}.{m.group(3)}") * _SI[m.group(2)]
    m = re.fullmatch(r"([0-9]*\.?[0-9]+(?:[eE][-+]?\d+)?)\s*([pnuµmkKMGR]?)\w*", s)
    if not m:
        raise ValueError(f"cannot parse value {text!r}")
    return float(m.group(1)) * _SI[m.group(2)]


# ---------------------------------------------------------------------------
# Binding: what a factory sees
# ---------------------------------------------------------------------------
class Binding:
    """A component plus the node of each of its pins.

    Attributes:
        comp: the ``sim.netlist.Component``.
        ref: reference designator (use it as the part name).
        params: ``sim.params.for_mpn(comp.mpn)`` (may be None).
    """

    def __init__(self, comp, node_of: Callable[[str, str], str | None]):
        self.comp, self.ref = comp, comp.ref
        self._node_of = node_of
        self.params = params.for_mpn(comp.mpn)

    def node(self, pin) -> str:
        """Node of pin number ``pin``; an unconnected pin gets a private open node."""
        p = self.comp.pins.get(str(pin))
        if p is None:
            raise KeyError(f"{self.ref} has no pin {pin!r}")
        n = self._node_of(self.ref, str(pin)) if p.net else None
        return n if n is not None else f"{self.ref}.nc{pin}"

    def net(self, pin) -> str | None:
        """Schematic net of pin number ``pin``."""
        return self.comp.pins[str(pin)].net

    def pins_named(self, name: str) -> list[str]:
        """Pin numbers whose pin name is ``name``."""
        return [n for n, p in self.comp.pins.items() if p.name == name]

    def node_named(self, name: str) -> str:
        """Node of the first pin called ``name``."""
        nums = self.pins_named(name)
        if not nums:
            raise KeyError(f"{self.ref} has no pin named {name!r}")
        return self.node(nums[0])

    @property
    def value(self) -> float:
        return parse_value(self.comp.value)

    def nominal(self) -> float:
        """Highest nominal rail voltage on any pin (0 when none is a rail)."""
        return max((NET_NOMINAL.get(p.net, 0.0) for p in self.comp.pins.values()), default=0.0)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------
@dataclass
class Entry:
    """One registered factory and its match criteria."""
    name: str
    factory: Callable[[Binding], "Part | list[Part] | None"]
    lib_id: str | tuple[str, ...] | None = None
    mpn: str | None = None
    value: str | None = None
    ref_prefix: str | None = None
    match: Callable | None = None
    priority: int = 0
    kind: str = "model"            # "model", "interface" (connector) or "mechanical"

    def matches(self, comp) -> bool:
        if self.lib_id is not None:
            pats = (self.lib_id,) if isinstance(self.lib_id, str) else tuple(self.lib_id)
            if not any(comp.lib_id.startswith(p[:-1]) if p.endswith("*") else comp.lib_id == p
                       for p in pats):
                return False
        if self.mpn is not None:
            m = comp.mpn or ""
            if not (m == self.mpn or m.startswith(self.mpn)):
                return False
        if self.value is not None and not re.search(self.value, comp.value or ""):
            return False
        if self.ref_prefix is not None and not re.match(re.escape(self.ref_prefix) + r"\d",
                                                        comp.ref):
            return False
        if self.match is not None and not self.match(comp):
            return False
        return True

    @property
    def specificity(self) -> int:
        return sum(x is not None for x in (self.lib_id, self.mpn, self.value,
                                           self.ref_prefix, self.match))


@dataclass
class Mapped:
    """A component that was turned into parts."""
    ref: str
    model: str
    kind: str
    parts: list[Part]


@dataclass
class Unmapped:
    """A component with no model, and why."""
    ref: str
    lib_id: str
    value: str
    mpn: str | None
    reason: str


@dataclass
class Registry:
    """Ordered collection of :class:`Entry` objects."""
    entries: list[Entry] = field(default_factory=list)
    plugin_errors: dict[str, str] = field(default_factory=dict)

    def register(self, *, name: str | None = None,
                 lib_id: str | tuple[str, ...] | None = None,
                 mpn: str | None = None, value: str | None = None,
                 ref_prefix: str | None = None, match: Callable | None = None,
                 priority: int = 0, kind: str = "model"):
        """Decorator that registers ``factory(binding) -> Part | [Part] | None``.

        Registering the same ``name`` again replaces the earlier entry, so a
        chip module can be re-imported safely.
        """
        def deco(fn):
            ent = Entry(name or fn.__name__, fn, lib_id, mpn, value, ref_prefix, match,
                        priority, kind)
            self.entries = [e for e in self.entries if e.name != ent.name] + [ent]
            return fn
        return deco

    def resolve(self, comp) -> Entry | None:
        """Best entry for ``comp`` or None."""
        cands = [e for e in self.entries if e.matches(comp)]
        if not cands:
            return None
        return max(cands, key=lambda e: (e.priority, e.specificity))

    def build(self, comp, node_of: Callable[[str, str], str | None]) -> Mapped | Unmapped:
        """Turn one component into parts (or explain why not)."""
        def unmapped(reason):
            return Unmapped(comp.ref, comp.lib_id, comp.value, comp.mpn, reason)
        if comp.dnp:
            return unmapped("DNP")
        ent = self.resolve(comp)
        if ent is None:
            return unmapped("no registered model")
        try:
            out = ent.factory(Binding(comp, node_of))
        except Exception as exc:               # report, do not hide
            return unmapped(f"{ent.name} failed: {type(exc).__name__}: {exc}")
        parts = [] if out is None else ([out] if isinstance(out, Part) else list(out))
        return Mapped(comp.ref, ent.name, ent.kind, parts)


#: The global registry; chip modules use ``sim.registry.register``.
REGISTRY = Registry()
register = REGISTRY.register

#: Packages scanned by :func:`load_plugins` (modules that do not exist are skipped).
PLUGIN_PACKAGES = ("sim.chips", "sim.parts")
_NOT_PLUGINS = {"sim.parts.passive", "sim.parts.digital"}


def load_plugins(registry: Registry = REGISTRY) -> list[str]:
    """Import every module in ``sim.chips`` and ``sim.parts`` so they self-register.

    Returns the modules imported. Import errors are kept in
    ``registry.plugin_errors`` (module -> message) instead of being raised.
    """
    loaded = []
    for pkg_name in PLUGIN_PACKAGES:
        try:
            pkg = importlib.import_module(pkg_name)
        except ModuleNotFoundError:
            continue
        for info in pkgutil.iter_modules(getattr(pkg, "__path__", [])):
            mod = f"{pkg_name}.{info.name}"
            if mod in _NOT_PLUGINS or info.name.startswith("_"):
                continue
            try:
                importlib.import_module(mod)
                loaded.append(mod)
                registry.plugin_errors.pop(mod, None)
            except Exception as exc:
                registry.plugin_errors[mod] = f"{type(exc).__name__}: {exc}"
    return loaded


# ---------------------------------------------------------------------------
# Passive factories
# ---------------------------------------------------------------------------
def _two(b: Binding, p1: str = "1", p2: str = "2") -> tuple[str, str]:
    return b.node(p1), b.node(p2)


@register(name="resistor", lib_id=("Device:R", "Device:R_Small", "Device:R_US"))
def _resistor(b: Binding):
    """Device:R / R_Small; tolerance from the MPN letter: Yageo RC0603**F**R or UniOhm 1206W4**F**1002T5E."""
    mpn = b.comp.mpn or ""
    uniohm = len(mpn) > 6 and mpn[:4].isdigit() and mpn[4] == "W"
    tol = params.RESISTOR_TOL.get(mpn[6:7], 0.0) if (mpn.startswith("RC") or uniohm) else 0.0
    return pv.Resistor(b.ref, *_two(b), b.value, tol=tol)


@register(name="capacitor", lib_id=("Device:C", "Device:C_Small", "Device:C_Polarized*"))
def _capacitor(b: Binding):
    """MLCC with ESR (params.MLCC) and DC-bias derating at the rail voltage."""
    c = b.value
    v = b.nominal()
    key = f"{b.comp.mpn}@{v:g}V"
    c *= params.MLCC["dc_bias_derating"].get(key, 1.0)
    return pv.Capacitor(b.ref, *_two(b), c, esr=params.MLCC["ESR"])


@register(name="inductor", lib_id=("Device:L", "Device:L_Small"))
def _inductor(b: Binding):
    return pv.Inductor(b.ref, *_two(b), b.value)


@register(name="ptc_fuse", lib_id="Device:Polyfuse*")
def _ptc(b: Binding):
    if b.params is None:
        raise ValueError(f"no PTC params for MPN {b.comp.mpn!r}")
    return pv.PTCFuse.from_params(b.ref, *_two(b), b.params)


@register(name="led", lib_id="Device:LED*", priority=1)
def _led(b: Binding):
    """LED as a Shockley diode fitted in params (LED_LTST_C191KGKT)."""
    p = b.params or params.LED_LTST_C191KGKT
    return pv.Diode(b.ref, b.node_named("A"), b.node_named("K"), is_=p["Is"],
                    n=p["n_ideality"])


@register(name="diode", lib_id=("Device:D", "Device:D_Small", "Device:D_Schottky*"))
def _diode(b: Binding):
    return pv.Diode(b.ref, b.node_named("A"), b.node_named("K"))


@register(name="crystal", lib_id="Device:Crystal*")
def _crystal(b: Binding):
    """Crystal / Crystal_GND24: BVD model between pins 1 and the other crystal pin.

    The GND24 case pins (2, 4) only touch the lid and carry no current.
    """
    other = "3" if "3" in b.comp.pins else "2"
    if b.params is None:
        raise ValueError(f"no crystal params for MPN {b.comp.mpn!r}")
    return pv.Crystal.from_params(b.ref, b.node("1"), b.node(other), b.params)


@register(name="button", lib_id="Switch:SW_Push*")
def _button(b: Binding):
    p = b.params or params.SW_UK_B0240
    return pv.Button(b.ref, *_two(b), r_on=p["R_on"], r_off=p["R_off"])


@register(name="mechanical", lib_id="Mechanical:*", kind="mechanical")
def _mechanical(b: Binding):
    """Mounting holes and fiducials: nothing electrical."""
    return None


def ext_node(ref: str, label: str) -> str:
    """External (cable side) node of connector ``ref``: ``"J1:VBUS"``."""
    return f"{ref}:{label}"


def connector_groups(comp) -> dict[str, list[str]]:
    """``{label: [pin numbers]}`` for a connector, one group per net.

    The plug shorts pins of the same net (e.g. the four USB-C VBUS pins), so
    they share one external node. The label is the pin name when all pins of
    the group share it, else the net name; collisions get the pin number.
    """
    by_net: dict[str, list[str]] = {}
    for num, p in comp.pins.items():
        if p.net and not p.no_connect and not p.net.startswith("unconnected-"):
            by_net.setdefault(p.net, []).append(num)
    out: dict[str, list[str]] = {}
    for net, nums in by_net.items():
        names = {comp.pins[n].name for n in nums}
        label = names.pop() if len(names) == 1 and comp.pins[nums[0]].name else net
        if label in out:
            label = f"{label}_{nums[0]}"
        out[label] = nums
    return out


@register(name="connector", lib_id="Connector*", kind="interface")
def _connector(b: Binding):
    """Each connector pin is a contact resistance from its pad to an external node.

    External nodes are ``ext_node(ref, label)`` (see :func:`connector_groups`);
    scenarios attach sources, cables and devices there.
    """
    p = b.params or {}
    r, i_rated = p.get("contact_R", 0.03), p.get("I_rating")
    parts = []
    for label, nums in connector_groups(b.comp).items():
        ext = ext_node(b.ref, label)
        for num in nums:
            parts.append(pv.ConnectorPin(f"{b.ref}.{num}", b.node(num), ext, r_contact=r,
                                         i_rated=i_rated))
    return parts


__all__ = ["REGISTRY", "Registry", "Entry", "Binding", "Mapped", "Unmapped", "register",
           "load_plugins", "parse_value", "ext_node", "connector_groups", "NET_NOMINAL"]
