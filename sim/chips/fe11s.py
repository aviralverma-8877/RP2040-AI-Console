"""Terminus FE1.1s (U5): 4-port USB 2.0 hub, behavioral model.

Source: FE1.1s datasheet Rev B (B12.8, linked from LCSC C42383361), via
``params.FE11S`` and the rev 1.1 fix list (section A1).

What the model does:

* **Power-pin configuration check** (:func:`rev_b_config_issues`): Rev B in
  3.3 V-only mode wants pin 21 (VD33F) on 3.3 V, pin 20 (VDD5) NC, pins 12
  (VD18_O) and 28 (VD18) NC, pin 13 (VD33) NC or tied to pin 21. Each
  deviation is listed in ``config_issues``.
* **Supply**: runs when pin 21 >= 3.0 V (``VD33_range``). Supply current is a
  :class:`~sim.chips.periph.ResistiveLoad` on pin 21: suspend current in reset,
  ``I_active_fs_mA`` (45 mA) when running with FS/LS devices.
* **Reset / VBUSM / clock**: runs only with XRSTJ (pin 17) high, VBUSM (pin 18)
  high and ``clock_ok`` (crystal Y2 on XIN/XOUT pins 3/2).
* **Straps** DRV/CHRGEN (pin 22) and LED2/JLEDEN (pin 24) have no internal
  pull (fix list A1 d). They are read when the hub leaves reset; a floating
  strap (no pull on the board) reads indeterminate through a
  :class:`~sim.chips.periph.FloatBias` and is listed in ``strap_floating``.
* **REXT** (pin 14): the pin holds a reference voltage (1.2 V [est]) and the
  bias current is V/REXT; ``rext_ohm`` is what the chip "sees" (design value
  2.7 k 1 %).
* **Upstream** (DPU 16 / DMU 15): 1.5 k pull-up on D+ to pin 21 while running.
  The hub counts as *configured* once a host enumerates it.
* **Downstream ports 1-4** (DPn/DMn, pins 11/10, 9/8, 7/6, 5/4): 15 k
  pull-downs while running; when configured, each port that sees D+ (FS) or
  D- (LS) high enumerates the matching device in ``port_devices``.
"""

from __future__ import annotations

from sim import params
from sim.chips.periph import (FloatBias, ResistiveLoad, USB, USB_LEVELS, UsbDevice, _note,
                              wired)
from sim.parts import Part
from sim.parts.digital import LogicLevels, Pin
from sim.registry import register

P = params.FE11S

#: Extra FE1.1s numbers not tabulated in params.FE11S.
FE_EXTRA = {
    "VIH_frac": 0.7, "VIL_frac": 0.3,  # x VD33, CMOS inputs (XRSTJ, straps) [est; DS DC table not captured]
    "V_rext": 1.2,                      # V, bandgap reference on REXT [est, typical USB PHY bias]
    "R_rext_out": 10.0,                 # ohm, output resistance of the REXT reference [est]
    "VD33_run_min": P["VD33_range"][0],  # V, 3.0 V [verify]
    "rext_tol": 0.01,                   # REXT must be 1 % (DS app circuit) [DS]
}

#: Pin numbers (FE1.1s SSOP-28, Rev B pinout) [DS].
PIN = {"VSS": "1", "XOUT": "2", "XIN": "3", "VD18_O": "12", "VD33": "13", "REXT": "14",
       "DMU": "15", "DPU": "16", "XRSTJ": "17", "VBUSM": "18", "BUSJ": "19", "VDD5": "20",
       "VD33F": "21", "DRV": "22", "LED1": "23", "LED2": "24", "PWRJ": "25", "OVCJ": "26",
       "TESTJ": "27", "VD18": "28"}
PORT_PINS = {1: ("11", "10"), 2: ("9", "8"), 3: ("7", "6"), 4: ("5", "4")}   # (DP, DM)
STRAPS = {"22": "DRV/CHRGEN", "24": "LED2/JLEDEN"}


def _is_nc(net: str | None, no_connect: bool = False) -> bool:
    return net is None or no_connect or str(net).startswith("unconnected-")


def rev_b_config_issues(pins: dict[str, tuple[str | None, bool]],
                        rail: str = "+3V3") -> list[str]:
    """Check FE1.1s power pins against the Rev B 3.3 V-only configuration.

    Args:
        pins: ``{pin number: (net, no_connect)}`` for the FE1.1s.
        rail: the 3.3 V net name.

    Returns:
        A list of human-readable issues (empty when the config is right).
    """
    out = []
    net = {n: pins.get(n, (None, True)) for n in PIN.values()}
    v33f = net[PIN["VD33F"]][0]
    if v33f != rail:
        out.append(f"pin 21 VD33F must be on {rail} (is {v33f})")
    if not _is_nc(*net[PIN["VDD5"]]):
        out.append(f"pin 20 VDD5 must be NC in 3.3 V-only mode (is on {net[PIN['VDD5']][0]}); "
                   "Rev B: 4.5-5.5 V input, 'should be No-Connection' with external 3.3 V")
    for pn, nm in ((PIN["VD18_O"], "VD18_O"), (PIN["VD18"], "VD18")):
        if not _is_nc(*net[pn]):
            out.append(f"pin {pn} {nm} must be NC on Rev B (is on {net[pn][0]}); "
                       "1.8 V pins were only used before Revision B")
    n13 = net[PIN["VD33"]]
    if not _is_nc(*n13) and n13[0] != v33f:
        out.append(f"pin 13 VD33 must be NC or tied to pin 21 (is on {n13[0]})")
    if _is_nc(*net[PIN["VSS"]]):
        out.append("pin 1 VSS not connected")
    return out


class _RefPin(Part):
    """REXT reference: ``v`` behind ``r_out`` when on, high-Z when off."""

    branches = 1

    def __init__(self, name: str, node: str, gnd: str, v: float, r_out: float):
        super().__init__(name, (node, gnd))
        self.v, self.r_out, self.on = v, r_out, False

    def stamp(self, ctx) -> None:
        if self.on:
            ctx.add_vsource(self.nodes[0], self.nodes[1], self.v, 0, self.r_out)
        else:
            ctx.add_vsource(self.nodes[0], self.nodes[1], 0.0, 0, 1e9)


class Fe11s(UsbDevice):
    """FE1.1s hub. ``nodes`` maps pin numbers (strings) to nodes.

    Args:
        name: reference (``"U5"``).
        nodes: ``{pin number: node}`` for all 28 pins.
        pin_nets: ``{pin number: (net, no_connect)}`` for the config check
            (optional; default: no config check).
        clock_ok: crystal oscillator runs (set False to model a dead Y2).
        port_devices: devices (``UsbGamepad`` ...) that may sit on the ports.
    """

    speed = "FS"

    def __init__(self, name: str, nodes: dict[str, str],
                 pin_nets: dict[str, tuple[str | None, bool]] | None = None,
                 clock_ok: bool = True, port_devices: list | None = None, p: dict = P):
        super().__init__(name, ())
        self.p, self.n = p, dict(nodes)
        self.vdd, self.gnd = nodes[PIN["VD33F"]], nodes[PIN["VSS"]]
        self.config_issues = rev_b_config_issues(pin_nets) if pin_nets else []
        self.clock_ok = clock_ok
        self.port_devices = list(port_devices or [])
        lv = LogicLevels(FE_EXTRA["VIL_frac"] * 3.3, FE_EXTRA["VIH_frac"] * 3.3, 0.0)
        mk = lambda key, pn: Pin(f"{name}.{key}", nodes[pn], vdd=self.vdd, gnd=self.gnd,  # noqa: E731
                                 levels=lv)
        self.xrstj, self.vbusm = mk("XRSTJ", PIN["XRSTJ"]), mk("VBUSM", PIN["VBUSM"])
        self.ovcj = mk("OVCJ", PIN["OVCJ"])
        self.straps = {pn: mk(f"STRAP{pn}", pn) for pn in STRAPS}
        self.strap_bias = [FloatBias(f"{name}.float{pn}", nodes[pn], v_mid=lv.mid)
                           for pn in STRAPS]
        self.dp_pin = Pin(f"{name}.DPU", nodes[PIN["DPU"]], vdd=self.vdd, gnd=self.gnd,
                          levels=USB_LEVELS, r_pull=USB["R_pu"])
        self.dm_pin = Pin(f"{name}.DMU", nodes[PIN["DMU"]], vdd=self.vdd, gnd=self.gnd,
                          levels=USB_LEVELS)
        self.ports = {}
        for k, (dp, dm) in PORT_PINS.items():
            self.ports[k] = tuple(Pin(f"{name}.{pol}{k}", nodes[pn], vdd=self.vdd, gnd=self.gnd,
                                      levels=USB_LEVELS, r_pull=USB["R_pd"])
                                  for pol, pn in (("DP", dp), ("DM", dm)))
        self.rext = _RefPin(f"{name}.REXTref", nodes[PIN["REXT"]], self.gnd,
                            FE_EXTRA["V_rext"], FE_EXTRA["R_rext_out"])
        self.load = ResistiveLoad(f"{name}.Idd", self.vdd, self.gnd, 0.0, v_nom=3.3)
        # state
        self.powered = self.running = False
        self.v_dd = 0.0
        self.strap_values: dict[str, int | None] = {pn: None for pn in STRAPS}
        self.strap_floating: list[str] = []
        self.rext_ohm: float | None = None
        self.port_state: dict[int, str | None] = {k: None for k in self.ports}
        self.port_device: dict[int, object | None] = {k: None for k in self.ports}
        self.overcurrent = False
        self._t = 0.0
        self._want_running = False

    def subparts(self):
        port_pins = [pin for pair in self.ports.values() for pin in pair]
        return [self.xrstj, self.vbusm, self.ovcj, *self.straps.values(), *self.strap_bias,
                self.dp_pin, self.dm_pin, *port_pins, self.rext, self.load]

    def stamp(self, ctx) -> None:
        pass

    # ---- behaviour --------------------------------------------------------
    def sample(self, t, sol):
        self._t = t
        self.v_dd = sol.vd(self.vdd, self.gnd)
        self.powered = self.v_dd >= FE_EXTRA["VD33_run_min"]
        rst = self.xrstj.read(sol)
        vbusm = self.vbusm.read(sol)
        self.overcurrent = self.ovcj.read(sol) == 0 and self.powered
        want = self.powered and rst == 1 and vbusm == 1 and self.clock_ok
        if want and not self.running:            # leaving reset: latch the straps
            self.strap_floating = []
            for pn, pin in self.straps.items():
                v = pin.read(sol)
                self.strap_values[pn] = None if pin.indeterminate else v
                if pin.indeterminate:
                    self.strap_floating.append(f"pin {pn} {STRAPS[pn]} at {pin.voltage:.2f} V")
            if self.strap_floating:
                _note(self, t, "floating straps: " + "; ".join(self.strap_floating))
        self._want_running = want
        if self.running and self.rext.on:
            i = -sol.i(self.rext, 0)          # branch current is negative when sourcing
            v = sol.vd(self.rext.nodes[0], self.gnd)
            self.rext_ohm = v / i if i > 1e-9 else float("inf")
        if self.running and self.configured:
            self._scan_ports(t, sol)
        elif any(self.port_device.values()):
            self._drop_ports()
        return None

    def _scan_ports(self, t, sol) -> None:
        for k, (dp, dm) in self.ports.items():
            a, b = dp.read(sol), dm.read(sol)
            state = "FS" if a and not b else "LS" if b and not a else None
            node = dp.node if state == "FS" else dm.node if state == "LS" else None
            dev = None
            if node is not None:
                dev = next((d for d in self.port_devices if getattr(d, "attached", False)
                            and wired(self.circuit, node, d.pulled_node)), None)
            if dev is not self.port_device[k] and self.port_device[k] is not None:
                _note(self, t, f"port {k}: {self.port_device[k].name} detached")
                self.port_device[k].on_detached()
                self.port_device[k] = None
            self.port_state[k] = state
            if dev is not None and self.port_device[k] is None:
                self.port_device[k] = dev
                _note(self, t, f"port {k}: attach {state} {dev.name}")
                dev.on_enumerated(self)

    def _drop_ports(self) -> None:
        for k, dev in self.port_device.items():
            if dev is not None:
                dev.on_detached()
            self.port_device[k], self.port_state[k] = None, None

    def update(self, t) -> bool:
        changed = False
        if self._want_running != self.running:
            self.running = self._want_running
            _note(self, t, "running" if self.running else "stopped / in reset")
            if not self.running:
                self._drop_ports()
                self.on_detached()
        self.attached = self.running
        self.dp_pin.set_pull("up" if self.running else None)
        for dp, dm in self.ports.values():
            dp.set_pull("down" if self.running else None)
            dm.set_pull("down" if self.running else None)
        self.rext.on = self.running
        if not self.powered:
            i = 0.0
        elif not self.running:
            i = self.p["I_suspend_mA"] * 1e-3
        else:
            i = self.p["I_active_fs_mA"] * 1e-3
        changed |= self.load.set_current(i)
        changed |= self.take_logic_changed()
        pins = [self.dp_pin] + [p for pair in self.ports.values() for p in pair]
        for pin in pins:
            changed |= pin.take_changed()
        if self.rext.on != getattr(self, "_rext_was", False):
            self._rext_was = self.rext.on
            changed = True
        return changed

    def enumerated_ports(self) -> dict[int, str]:
        """``{port: device name}`` for configured downstream devices."""
        return {k: d.name for k, d in self.port_device.items() if d is not None}

    def status(self) -> dict:
        return {"powered": self.powered, "running": self.running, "configured": self.configured,
                "v_dd": self.v_dd, "config_issues": list(self.config_issues),
                "straps": dict(self.strap_values), "strap_floating": list(self.strap_floating),
                "rext_ohm": self.rext_ohm, "ports": dict(self.port_state),
                "enumerated": self.enumerated_ports(), "overcurrent": self.overcurrent}


@register(name="fe11s", mpn="FE1.1s", priority=10)
def make_fe11s(b):
    """Registry factory: U5 with its Rev B config check and crystal check."""
    nodes = {pn: b.node(pn) for pn in b.comp.pins}
    pin_nets = {pn: (p.net, p.no_connect) for pn, p in b.comp.pins.items()}
    xin, xout = pin_nets.get(PIN["XIN"]), pin_nets.get(PIN["XOUT"])
    clock_ok = bool(xin and xout and not _is_nc(*xin) and not _is_nc(*xout)
                    and xin[0] != xout[0])
    return Fe11s(b.ref, nodes, pin_nets, clock_ok=clock_ok, p=b.params or P)


__all__ = ["Fe11s", "make_fe11s", "rev_b_config_issues", "PIN", "PORT_PINS", "STRAPS",
           "FE_EXTRA"]
