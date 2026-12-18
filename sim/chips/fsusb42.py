"""onsemi FSUSB42 (U6): USB 2.0 DPDT switch, behavioral model.

Truth table (FSUSB42 datasheet, Table 1) [DS]:

    /OE  SEL   D+/D- connected to
    1    x     nothing (all switches off)
    0    0     HSD1+/HSD1-   (this board: USB-C J1, BOOTSEL / flashing)
    0    1     HSD2+/HSD2-   (this board: FE1.1s hub upstream)

Electrical model:

* Four :class:`~sim.parts.passive.Switch` parts (D+<->HSD1+, D-<->HSD1-,
  D+<->HSD2+, D-<->HSD2-). A closed switch is ``R_on`` (4.5 ohm typ, 6.5 max,
  ``params.FSUSB42``) stamped into the solver, an open one ``R_off`` (1 GOhm).
* SEL and /OE are :class:`~sim.parts.digital.Pin` inputs with the FSUSB42
  thresholds (VIL 0.5 V, VIH 1.3 V at VCC 2.7-3.6 V) and no internal pull.
  A :class:`~sim.chips.periph.FloatBias` on each makes an undriven, unpulled
  input read *indeterminate* (``sel_indeterminate``).
* VCC below 1.65 V (``VCC_range``) opens every switch. ``I_CC`` (1 uA) is a
  resistor from VCC to GND.

The route is re-evaluated in ``sample`` and applied in ``update``; while SEL
is indeterminate the last route is kept and the fact is recorded.
"""

from __future__ import annotations

from sim import params
from sim.chips.periph import FloatBias, _note
from sim.parts import Behavioral
from sim.parts.digital import LogicLevels, Pin
from sim.parts.passive import Resistor, Switch
from sim.registry import register

P = params.FSUSB42


class Fsusb42(Behavioral):
    """FSUSB42 2:1 USB switch.

    Args:
        name: reference (``"U6"``).
        nodes: ``{pin name: node}`` with keys ``VCC, SEL, D+, D-, GND, HSD1-,
            HSD1+, HSD2-, HSD2+, ~{OE}``.
        r_on: on-resistance (default ``R_on_typ``; pass ``P["R_on_max"]`` for
            the worst case).
    """

    ROUTES = ("HSD1", "HSD2")

    def __init__(self, name: str, nodes: dict[str, str], r_on: float = P["R_on_typ"],
                 r_off: float = P["R_off"], p: dict = P):
        super().__init__(name, ())
        self.p, self.n = p, dict(nodes)
        self.vcc, self.gnd = nodes["VCC"], nodes["GND"]
        lv = LogicLevels(p["SEL_VIL"], p["SEL_VIH"], 0.0)
        self.sel = Pin(f"{name}.SEL", nodes["SEL"], levels=lv)
        self.oe = Pin(f"{name}.OE", nodes["~{OE}"], levels=lv)
        # floating-input model biased to the middle of the threshold window
        self.bias = [FloatBias(f"{name}.SELfloat", nodes["SEL"], v_mid=lv.mid),
                     FloatBias(f"{name}.OEfloat", nodes["~{OE}"], v_mid=lv.mid)]
        self.sw = {}
        for route in self.ROUTES:
            for pol in "+-":
                self.sw[(route, pol)] = Switch(f"{name}.{route}{pol}", nodes[f"D{pol}"],
                                               nodes[f"{route}{pol}"], False, r_on, r_off)
        self.iq = Resistor(f"{name}.Iq", self.vcc, self.gnd, 3.3 / p["I_CC"])
        self.route: str | None = None        # "HSD1", "HSD2" or None (all off)
        self._want: str | None = None
        self.powered = False
        self.sel_indeterminate = False
        self.oe_indeterminate = False
        self.v_sel = 0.0

    def subparts(self):
        return [self.sel, self.oe, *self.bias, *self.sw.values(), self.iq]

    def stamp(self, ctx) -> None:
        pass

    @property
    def r_on(self) -> float:
        return next(iter(self.sw.values())).r_on

    def sample(self, t, sol):
        self.powered = sol.vd(self.vcc, self.gnd) >= self.p["VCC_range"][0]
        sel, oe = self.sel.read(sol), self.oe.read(sol)
        self.v_sel = self.sel.voltage
        self.sel_indeterminate = self.sel.indeterminate
        self.oe_indeterminate = self.oe.indeterminate
        if not self.powered or oe == 1:
            self._want = None
        elif self.sel_indeterminate:
            self._want = self.route          # keep the old route, flagged
        else:
            self._want = self.ROUTES[sel]
        return None

    def update(self, t) -> bool:
        if self._want == self.route:
            return False
        for (route, _), sw in self.sw.items():
            sw.set(route == self._want)
        _note(self, t, f"route {self.route} -> {self._want} (SEL {self.v_sel:.2f} V)")
        self.route = self._want
        return True

    def path_resistance(self, route: str, pol: str = "+") -> float:
        """Resistance of one switch in its present state (ohm)."""
        return self.sw[(route, pol)].r

    def status(self) -> dict:
        return {"route": self.route, "powered": self.powered, "v_sel": self.v_sel,
                "sel_indeterminate": self.sel_indeterminate,
                "oe_indeterminate": self.oe_indeterminate, "r_on": self.r_on}


@register(name="fsusb42", mpn="FSUSB42", priority=10)
def make_fsusb42(b):
    """Registry factory: U6 from its pin names."""
    names = ("VCC", "SEL", "D+", "D-", "GND", "HSD1-", "HSD1+", "HSD2-", "HSD2+", "~{OE}")
    return Fsusb42(b.ref, {n: b.node_named(n) for n in names}, p=b.params or P)


__all__ = ["Fsusb42", "make_fsusb42"]
