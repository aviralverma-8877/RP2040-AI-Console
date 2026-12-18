"""Off-board peripherals and small helper parts for the USB and video scenarios.

Peripherals (they plug into a connector's external nodes, e.g. ``"J8:VBUS"``):

* :class:`UsbGamepad` - USB HID gamepad: 1.5 k pull-up on D+ (full speed) or
  D- (low speed) from its own 3.3 V regulator, and a VBUS load of 100 mA typ
  (configurable up to 500 mA). Before it is configured it draws at most one
  unit load (100 mA, USB 2.0 sec 7.2.1).
* :class:`UsbPort` - a USB port as seen on the wire: ``role="host"`` puts
  15 k pull-downs on D+/D- and detects attach and speed; ``role="device"``
  puts the 1.5 k pull-up on D+ (used for the RP2040 PHY in BOOTSEL/device mode).
* :class:`UsbCHost` - a PC on the far end of the USB-C cable: 5 V VBUS behind
  a source resistance, Rp on CC (default USB power) and a host :class:`UsbPort`.
* :class:`HdmiSink` - a TV/monitor input: each TMDS line terminated with 50 ohm
  to AVcc = 3.3 V (HDMI 1.4 sec 4.2.4, ``params.HDMI_A``).

Helpers used by the chip models:

* :class:`ResistiveLoad` - a supply load set by current at a nominal voltage.
* :class:`FloatBias` - models a floating CMOS input drifting to mid-rail
  through a very high resistance, so a pin with no pull reads *indeterminate*
  instead of an artificial clean 0 V.
* :func:`settle_dc` - DC operating point with behavioral parts iterated to a
  fixed point (``Circuit.dc`` itself does not run ``sample``/``update``).

USB enumeration is logical, not protocol level: a host that sees an attach
(D+ or D- above VIH) looks for the device whose pulled-up line is at the same
voltage as its own (so the electrical path, e.g. the FSUSB42 route, decides who
is found) and calls ``device.on_enumerated(host)``.
"""

from __future__ import annotations

from sim import params
from sim.parts import Behavioral, Part
from sim.parts.digital import LogicLevels, Pin
from sim.parts.passive import Resistor, Switch, VSource

#: USB 2.0 full/low-speed signalling (USB 2.0 spec sec 7.1.5, Table 7-7) [DS].
USB = {
    "R_pu": 1.5e3,          # ohm, device pull-up to 3.0-3.6 V (1.425-1.575 k) [DS]
    "R_pd": 15e3,           # ohm, host/hub downstream pull-downs (14.25-24.8 k) [DS]
    "V_pu": 3.3,            # V, device pull-up supply (3.0-3.6 V) [DS]
    "VIH": 2.0, "VIL": 0.8,  # V, single-ended receiver thresholds [DS]
    "unit_load": 0.100,     # A, max before configuration (sec 7.2.1) [DS]
    "high_power_max": 0.500,  # A, max after configuration (5 unit loads) [DS]
    "VBUS_device_min": 4.0,   # V, below this a device is assumed off [est; spec: 4.40 V at device]
}
USB_LEVELS = LogicLevels(USB["VIL"], USB["VIH"], 0.0)

#: Floating-input model: mid-rail through 100 Mohm [est: CMOS input leakage and
#: board leakage leave an unpulled pin somewhere near VDD/2].
FLOAT_R = 100e6


# ---------------------------------------------------------------------------
# Helper parts
# ---------------------------------------------------------------------------
class ResistiveLoad(Part):
    """Load between ``a`` and ``b`` that draws ``i`` amps at ``v_nom`` volts.

    It is a conductance ``i / v_nom`` (current falls with the supply, as a
    linear-regulated device would below its dropout). ``set_current`` changes it.
    """

    def __init__(self, name: str, a: str, b: str, i: float = 0.0, v_nom: float = 5.0):
        super().__init__(name, (a, b))
        self.v_nom = float(v_nom)
        self.i_set = float(i)

    def set_current(self, i: float) -> bool:
        """Set the current at ``v_nom``; True if it changed."""
        changed = abs(float(i) - self.i_set) > 1e-12
        self.i_set = float(i)
        return changed

    @property
    def g(self) -> float:
        return max(self.i_set, 0.0) / self.v_nom

    def stamp(self, ctx) -> None:
        if self.g > 0:
            ctx.add_conductance(self.nodes[0], self.nodes[1], self.g)

    def currents(self, sol):
        i = sol.vd(*self.nodes) * self.g
        return [i, -i]


class FloatBias(Part):
    """Weak bias of ``node`` to ``v_mid`` through ``r`` (floating CMOS input model).

    Any real pull (10 k to 100 k) swamps it; with no pull the node sits at
    ``v_mid`` and a :class:`~sim.parts.digital.Pin` reading it reports
    ``indeterminate``. Use the middle of the reading pin's threshold window as
    ``v_mid`` (a floating input's logic value is undefined, so it must not
    land on a valid level by accident).
    """

    def __init__(self, name: str, node: str, v_mid: float = 1.65, r: float = FLOAT_R):
        super().__init__(name, (node,))
        self.v_mid, self.r = float(v_mid), float(r)

    def stamp(self, ctx) -> None:
        g = 1.0 / self.r
        ctx.add_conductance(self.nodes[0], "0", g)
        ctx.add_current("0", self.nodes[0], g * self.v_mid * ctx.srcfact)

    def currents(self, sol):
        return [(sol.v(self.nodes[0]) - self.v_mid) / self.r]


def settle_dc(ckt, t: float = 0.0, max_iter: int = 20):
    """DC point with every behavioral part's ``sample``/``update`` run to a fixed point.

    Returns the final ``Solution``. Raises ``RuntimeError`` if the parts keep
    changing after ``max_iter`` rounds (an oscillating logic loop).
    """
    op = ckt.dc(t)
    for _ in range(max_iter):
        beh = [p for p in ckt.parts.values() if hasattr(p, "sample")]
        for p in beh:
            p.sample(t, op)
        changed = False
        for p in beh:
            changed |= bool(p.update(t))
        if not changed:
            return op
        op = ckt.dc(t, guess=op.x)
    raise RuntimeError(f"settle_dc: behavioral parts did not settle in {max_iter} rounds")


def wired(ckt, a: str, b: str, r_max: float = 100.0) -> bool:
    """True if nodes ``a`` and ``b`` are joined by a chain of low resistances.

    Walks resistors, switches, connector pins (``.r`` <= ``r_max``, so an
    open FSUSB42 switch or an unplugged contact breaks the chain) and copper
    net wires. This is how a host finds *which* device is on its wire: the
    D+ voltages of two attached gamepads are equal, their wiring is not.
    """
    if a == b:
        return True
    from sim.nets import NetWire       # local import: sim.nets is heavier
    adj: dict[str, set[str]] = {}
    for p in ckt.parts.values():
        if isinstance(p, NetWire):
            ns = list(p.nodes)
        elif isinstance(p, (Resistor, Switch)) and len(p.nodes) == 2:
            if p.r > r_max:            # open switch, unplugged contact, pull resistor
                continue
            ns = list(p.nodes)
        else:
            continue
        for n in ns:
            adj.setdefault(n, set()).update(ns)
    seen, todo = {a}, [a]
    while todo:
        n = todo.pop()
        for m in adj.get(n, ()):
            if m == b:
                return True
            if m not in seen:
                seen.add(m)
                todo.append(m)
    return False


def _note(part: Part, t: float, text: str) -> None:
    ckt = getattr(part, "circuit", None)
    if ckt is not None:
        ckt.note(t, f"{part.name}: {text}")


# ---------------------------------------------------------------------------
# USB devices and hosts
# ---------------------------------------------------------------------------
class UsbDevice(Behavioral):
    """Common logic of something that attaches with a pull-up (gamepad, hub upstream).

    Subclasses set ``self.dp_pin``/``self.dm_pin`` and ``self.speed``
    (``"FS"`` pulls D+, ``"LS"`` pulls D-) and keep ``self.attached`` true
    while the pull-up is on.
    """

    speed = "FS"
    attached = False
    configured = False
    host = None

    @property
    def pulled_node(self) -> str:
        return (self.dp_pin if self.speed != "LS" else self.dm_pin).node

    _logic_changed = False

    def on_enumerated(self, host) -> None:
        """Called by the host (or hub) that enumerated this device."""
        if not self.configured:
            self.configured, self.host = True, host
            self._logic_changed = True
            _note(self, getattr(host, "_t", 0.0), f"enumerated by {host.name} ({self.speed})")

    def on_detached(self) -> None:
        if self.configured:
            self._logic_changed = True
            _note(self, getattr(self.host, "_t", 0.0), "detached / deconfigured")
        self.configured, self.host = False, None

    def take_logic_changed(self) -> bool:
        """True if enumeration state changed since the last call (clears it)."""
        c, self._logic_changed = self._logic_changed, False
        return c


class UsbPort(Behavioral):
    """A USB 2.0 FS/LS port on two nodes.

    ``role="host"``: 15 k pull-downs on D+ and D-; ``sample`` detects an attach
    and enumerates the matching device among ``candidates``.
    ``role="device"``: 1.5 k pull-up on D+ to ``v_pu`` (the RP2040 in BOOTSEL).
    ``role=None``: PHY off (both lines high-Z).

    Attributes after a sample: ``attached``, ``speed`` (``"FS"``/``"LS"``/None),
    ``device`` (the enumerated device or None), ``v_dp``, ``v_dm``.
    """

    def __init__(self, name: str, dp: str, dm: str, role: str | None = "host",
                 candidates: list | None = None, v_pu: float = USB["V_pu"]):
        super().__init__(name, ())
        self.dp_pin = Pin(f"{name}.DP", dp, vdd=v_pu, levels=USB_LEVELS, r_pull=USB["R_pd"])
        self.dm_pin = Pin(f"{name}.DM", dm, vdd=v_pu, levels=USB_LEVELS, r_pull=USB["R_pd"])
        self.candidates = list(candidates or [])
        self.role: str | None = None
        self.attached, self.speed, self.device = False, None, None
        self.v_dp = self.v_dm = 0.0
        self.configured = False          # device role: enumerated by a host
        self.host = None
        self._t = 0.0
        self.set_role(role)

    @property
    def pulled_node(self) -> str:        # device role: D+ carries the pull-up
        return self.dp_pin.node

    def on_enumerated(self, host) -> None:
        if not self.configured:
            self.configured, self.host = True, host
            _note(self, host._t, f"enumerated by {host.name}")

    def on_detached(self) -> None:
        self.configured, self.host = False, None

    def set_role(self, role: str | None) -> bool:
        """Switch between ``"host"``, ``"device"`` and ``None`` (PHY off)."""
        if role not in ("host", "device", None):
            raise ValueError(f"bad USB role {role!r}")
        self.role = role
        if role == "host":
            self.dp_pin.r_pull = self.dm_pin.r_pull = USB["R_pd"]
            a, b = self.dp_pin.set_pull("down"), self.dm_pin.set_pull("down")
        elif role == "device":
            self.dp_pin.r_pull = USB["R_pu"]
            a, b = self.dp_pin.set_pull("up"), self.dm_pin.set_pull(None)
            self.dp_pin._changed = True
        else:
            a, b = self.dp_pin.set_pull(None), self.dm_pin.set_pull(None)
        if role != "host":
            self._drop_device()
        return a or b

    @property
    def attached_as_device(self) -> bool:
        return self.role == "device"

    def subparts(self):
        return [self.dp_pin, self.dm_pin]

    def stamp(self, ctx) -> None:
        pass

    def _drop_device(self) -> None:
        if self.device is not None:
            _note(self, self._t, f"{self.device.name} detached")
            self.device.on_detached()
        self.device, self.attached, self.speed = None, False, None

    def _match(self, node: str):
        """Attached candidate whose pulled line is wired to ``node``."""
        for dev in self.candidates:
            if dev is self or not (getattr(dev, "attached", False)
                                   or getattr(dev, "attached_as_device", False)):
                continue
            if wired(self.circuit, node, dev.pulled_node):
                return dev
        return None

    def sample(self, t, sol):
        self._t = t
        self.v_dp, self.v_dm = sol.v(self.dp_pin.node), sol.v(self.dm_pin.node)
        if self.role != "host":
            return None
        dp, dm = self.dp_pin.read(sol), self.dm_pin.read(sol)
        speed = "FS" if dp and not dm else "LS" if dm and not dp else None
        if speed is None:
            if self.attached:
                self._drop_device()
            return None
        dev = self._match(self.dp_pin.node if speed == "FS" else self.dm_pin.node)
        if self.device is not None and dev is not self.device:
            self._drop_device()
        self.attached, self.speed = True, speed
        if dev is not None and self.device is None:
            self.device = dev
            _note(self, t, f"attach {speed}: {dev.name}")
            dev.on_enumerated(self)
        return None

    def update(self, t) -> bool:
        return self.dp_pin.take_changed() | self.dm_pin.take_changed()


class UsbGamepad(UsbDevice):
    """USB HID gamepad on the cable side of a USB-A port.

    Args:
        name: part name, e.g. ``"PAD1"``.
        vbus, dp, dm, gnd: the connector's external nodes (``"J8:VBUS"`` ...).
        i_active: VBUS current once configured (A); 100 mA typ, up to 500 mA.
        i_unconfigured: current before enumeration (capped at one unit load).
        speed: ``"FS"`` (pull-up on D+) or ``"LS"`` (pull-up on D-).
    """

    def __init__(self, name: str, vbus: str, dp: str, dm: str, gnd: str = "0",
                 i_active: float = 0.100, i_unconfigured: float = 0.050, speed: str = "FS"):
        super().__init__(name, ())
        if not 0 <= i_active <= USB["high_power_max"]:
            raise ValueError(f"{name}: i_active {i_active} A outside 0..0.5 A")
        self.vbus, self.gnd, self.speed = vbus, gnd, speed
        self.i_active = float(i_active)
        self.i_unconfigured = min(float(i_unconfigured), USB["unit_load"])
        self.dp_pin = Pin(f"{name}.DP", dp, vdd=USB["V_pu"], gnd=gnd, levels=USB_LEVELS,
                          r_pull=USB["R_pu"])
        self.dm_pin = Pin(f"{name}.DM", dm, vdd=USB["V_pu"], gnd=gnd, levels=USB_LEVELS,
                          r_pull=USB["R_pu"])
        self.load = ResistiveLoad(f"{name}.load", vbus, gnd, 0.0, v_nom=5.0)
        self.powered = False
        self.v_bus = 0.0

    def subparts(self):
        return [self.dp_pin, self.dm_pin, self.load]

    def stamp(self, ctx) -> None:
        pass

    def sample(self, t, sol):
        self.v_bus = sol.vd(self.vbus, self.gnd)
        self.powered = self.v_bus >= USB["VBUS_device_min"]
        return None

    def update(self, t) -> bool:
        pull_pin = self.dp_pin if self.speed != "LS" else self.dm_pin
        other = self.dm_pin if pull_pin is self.dp_pin else self.dp_pin
        pull_pin.set_pull("up" if self.powered else None)
        other.set_pull(None)
        self.attached = self.powered
        if not self.powered and self.configured:
            self.on_detached()
        i = 0.0 if not self.powered else (self.i_active if self.configured
                                          else self.i_unconfigured)
        changed = self.load.set_current(i) | self.take_logic_changed()
        return changed | pull_pin.take_changed() | other.take_changed()

    def current(self, sol) -> float:
        """VBUS current drawn now (A)."""
        return self.load.currents(sol)[0]


class UsbCHost(Behavioral):
    """A PC (or charger with data) on the far end of the USB-C cable at J1.

    Parts: VBUS source ``v_bus`` behind ``r_source`` (cable + source), Rp from
    5 V to each CC (default USB power: 56 k, Type-C spec Table 4-24) and a host
    :class:`UsbPort` on D+/D-. ``cc_voltages(sol)`` and ``cc_ok(sol)`` check the
    vRd window for default power (0.25-0.61 V, Table 4-36).
    """

    def __init__(self, name: str, vbus: str, gnd: str, dp: str, dm: str,
                 cc1: str | None = None, cc2: str | None = None, v_bus: float = 5.0,
                 r_source: float = 0.05, candidates: list | None = None):
        super().__init__(name, ())
        p = params.USB_C_RECEPTACLE
        self.src = VSource(f"{name}.VBUS", vbus, gnd, v_bus, r=r_source)
        self.gnd = gnd
        self.rp = [Resistor(f"{name}.Rp{k + 1}", vbus, cc, p["Rp_default_to_5V"])
                   for k, cc in enumerate((cc1, cc2)) if cc]
        self.cc = [cc for cc in (cc1, cc2) if cc]
        self.port = UsbPort(f"{name}.USB", dp, dm, "host", candidates)

    def subparts(self):
        return [self.src, *self.rp, self.port]

    def stamp(self, ctx) -> None:
        pass

    def current(self, sol) -> float:
        """Current delivered on VBUS (A, positive out of the host)."""
        return -sol.i(self.src, 0)

    def cc_voltages(self, sol) -> list[float]:
        return [sol.vd(cc, self.gnd) for cc in self.cc]

    def cc_ok(self, sol) -> bool:
        lo, hi = params.USB_C_RECEPTACLE["vRd_default"]
        return bool(self.cc) and all(lo <= v <= hi for v in self.cc_voltages(sol))


# ---------------------------------------------------------------------------
# HDMI sink
# ---------------------------------------------------------------------------
class HdmiSink(Part):
    """HDMI receiver input: every TMDS line terminated 50 ohm to AVcc (3.3 V).

    Args:
        name: e.g. ``"TV"``.
        lines: ``{label: node}``, e.g. ``{"D0+": "J2:D0+", ...}``.
        gnd: sink ground node (the connector's GND external node).
        avcc / r_term: termination supply and resistance (``params.HDMI_A``).
        i_5v / plus5v: optional load on the +5V pin (the HDMI spec lets a sink
            draw up to 10 mA from it).
    """

    def __init__(self, name: str, lines: dict[str, str], gnd: str = "0",
                 avcc: float = params.HDMI_A["sink_AVcc"],
                 r_term: float = params.HDMI_A["sink_term_R"],
                 plus5v: str | None = None, i_5v: float = 0.0):
        super().__init__(name, ())
        self.lines, self.gnd, self.avcc, self.r_term = dict(lines), gnd, avcc, r_term
        rail = f"{name}.AVcc"
        self.supply = VSource(f"{name}.AVccSrc", rail, gnd, avcc)
        self.terms = {lab: Resistor(f"{name}.Rt[{lab}]", node, rail, r_term)
                      for lab, node in self.lines.items()}
        self.load5 = ResistiveLoad(f"{name}.5V", plus5v, gnd, i_5v, 5.0) if plus5v else None

    def subparts(self):
        return [self.supply, *self.terms.values()] + ([self.load5] if self.load5 else [])

    def stamp(self, ctx) -> None:
        pass

    def levels(self, sol) -> dict[str, float]:
        """Voltage of every line at the sink pins (V, to sink ground)."""
        return {lab: sol.vd(node, self.gnd) for lab, node in self.lines.items()}

    def line_currents(self, sol) -> dict[str, float]:
        """Current flowing from AVcc out of the sink into each line (A)."""
        return {lab: -r.currents(sol)[0] for lab, r in self.terms.items()}


__all__ = ["USB", "USB_LEVELS", "FLOAT_R", "ResistiveLoad", "FloatBias", "settle_dc",
           "UsbDevice", "UsbPort", "UsbGamepad", "UsbCHost", "HdmiSink"]
