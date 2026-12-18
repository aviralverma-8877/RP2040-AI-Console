"""RP2040 (U1) behavioral model.

What is modelled (numbers in ``sim.params.RP2040`` with datasheet sections):

* **Pads**: every GPIO0..29, the six QSPI pads, SWCLK/SWDIO, RUN and USB
  D+/D- are :class:`sim.parts.digital.Pin` objects powered from the nearest
  IOVDD pad (USB pads from USB_VDD), so pin current is drawn from the rail
  and the copper model sees it. Per GPIO: function select (SIO, SPI, PIO0/1,
  NULL), output enable, drive strength 2/4/8/12 mA, pull-up/down, input
  enable. Reset state per DS sec 2.19.6: FUNCSEL = NULL, pull-down, 4 mA.
  ``gpio_get`` returns the value sampled at the last solver point (the
  2-flop input synchroniser delay, ~16 ns, is far below the solver step).
* **Supplies**: an internal core regulator (VREG_VIN -> VREG_VOUT, DS sec
  2.10) and conductance loads on DVDD (current vs clock and activity),
  IOVDD (static), USB_VDD (PHY on) and ADC_AVDD.
* **Reset / boot**: power-good needs IOVDD >= IOVDD_min and DVDD above the
  POR threshold; RUN low holds reset. On release the "bootrom" samples
  QSPI_SS with its pull-up (DS sec 2.8.1): low -> USB boot (D+ pull-up after
  the XOSC start delay); high -> flash boot: JEDEC ID (0x9F) and a 0x03 read
  of the first 4 bytes over the QSPI pads, bit by bit, then the firmware
  starts. A flash that does not answer falls back to USB boot, as the real
  bootrom does when boot2 fails its CRC.
* **XOSC**: not simulated at 12 MHz. ``xosc_ok`` (see :func:`crystal_check`)
  says whether the crystal load is right; without it the USB PHY cannot be
  used.
* **Peripherals**: SPI0/SPI1 (hardware pin roles, SDK baud-rate maths), a
  PIO-lite (bit-level SPI or word patterns on any pins), and a USB PHY stub
  (pull states, line state, host enumeration of device models).

Firmware is a Python generator (see ``sim.firmware.api``) stepped from
``sample``. It yields a wake time (float, absolute seconds), a predicate
(callable) or a :class:`Wait`; ``None`` resumes at once.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from sim import params
from sim.parts import Behavioral, Part
from sim.parts.digital import LogicBus, Pin, SpiMaster
from sim.registry import register

P = params.RP2040

# GPIO function select values (DS sec 2.19.2; pico-sdk enum gpio_function)
FUNC_XIP, FUNC_SPI, FUNC_UART, FUNC_I2C, FUNC_PWM = 0, 1, 2, 3, 4
FUNC_SIO, FUNC_PIO0, FUNC_PIO1, FUNC_GPCK, FUNC_USB, FUNC_NULL = 5, 6, 7, 8, 9, 0x1F

# Bootrom timing. The real bootrom times are not tabulated; these are estimates.
T_BOOTSEL_SAMPLE = 20e-6     # s after reset release to sample QSPI_SS [est]
T_FLASH_GAP = 2e-6           # s CS-high gap between bootrom flash commands [est]
T_APP_START = 10e-6          # s from boot2 read to the first firmware instruction [est]
FLASH_BOOT_HZ = 1e6          # bootrom flash clock used in the sim (real: ROSC/div) [est]
CLK_PERI = 125e6             # Hz, clk_peri = clk_sys after the SDK's default init [DS 2.15]
I_RESET_mA = 1.0             # DVDD current held in reset [est]
SLEEP_FACTOR = 0.6           # DVDD dynamic current fraction while the core waits (WFE) [est]
VREG_DROPOUT = 0.15          # V, internal regulator dropout [est]
VREG_GM = 100.0              # S, regulator loop transconductance (0.1 mV per mA) [est]
USB_PULLUP_R = 1.5e3         # ohm, D+ device pull-up (USB 2.0 spec 7.1.5: 1.5 k) [DS]
USB_PULLDOWN_R = 15e3        # ohm, host pull-downs (USB 2.0 spec 7.1.5: 15 k) [DS]


def clean_pin_name(name: str) -> str:
    """``"~{QSPI_SS}"`` -> ``"QSPI_SS"``, ``"GPIO26/ADC0"`` -> ``"GPIO26"``."""
    return re.sub(r"~\{([^}]*)\}", r"\1", name or "").split("/")[0].strip()


def spi_role(gpio: int) -> tuple[int, str]:
    """(SPI instance, role) of a GPIO in function 1 (DS sec 2.19.2 table 278)."""
    return (gpio // 8) % 2, ("RX", "CSN", "SCK", "TX")[gpio % 4]


def spi_baud(baud: float, clk: float = CLK_PERI) -> float:
    """Actual SPI rate for a requested ``baud`` (pico-sdk ``spi_set_baudrate``)."""
    prescale = 2
    for prescale in range(2, 256, 2):
        if clk < (prescale + 2) * 256 * baud:
            break
    postdiv = 256
    for postdiv in range(256, 1, -1):
        if clk / (prescale * (postdiv - 1)) > baud:
            break
    return clk / (prescale * postdiv)


@dataclass
class Wait:
    """Firmware wait request: resume at ``until`` (s) or when ``cond()`` is true."""
    until: float | None = None
    cond: Callable[[], bool] | None = None


# ---------------------------------------------------------------------------
# Supply parts (subparts of a chip; the chip itself stamps nothing)
# ---------------------------------------------------------------------------
class SupplyLoad(Part):
    """Variable conductance from a supply node to ground (a chip's own draw).

    Set the target with :meth:`set_current` (amps at ``v_nom``); the part is
    a conductance so the draw falls to zero with the rail.
    """

    def __init__(self, name: str, node: str, v_nom: float, gnd: str = "0"):
        super().__init__(name, (node, gnd))
        self.v_nom, self.g, self.changed = float(v_nom), 0.0, False

    def set_current(self, amps: float) -> None:
        g = max(float(amps), 0.0) / self.v_nom
        if g != self.g:
            self.g, self.changed = g, True

    def stamp(self, ctx) -> None:
        ctx.add_conductance(self.nodes[0], self.nodes[1], self.g)

    def currents(self, sol):
        i = self.g * sol.vd(self.nodes[0], self.nodes[1])
        return [i, -i]


class CoreRegulator(Part):
    """RP2040 internal LDO: VREG_VIN -> VREG_VOUT (DS sec 2.10).

    The output is a Thevenin source ``min(vset, VIN - dropout)`` behind
    ``1/VREG_GM``; the current it delivers is drawn from VREG_VIN (the
    mirror uses the present Newton iterate, so ``nonlinear`` is set). Above
    ``i_max`` (100 mA, DS) the part records ``overload`` instead of limiting,
    which keeps Newton stable; a scenario checks the flag.
    """

    nonlinear = True
    branches = 1

    def __init__(self, name: str, vin: str, vout: str, vset: float = P["vreg_vout_default"],
                 i_max: float = P["vreg_I_max"]):
        super().__init__(name, (vin, vout))
        self.vset, self.i_max, self.enabled = float(vset), float(i_max), True
        self.overload = False

    def target(self, vin: float) -> float:
        """Output set point at input ``vin`` (dropout-limited, 0 when disabled)."""
        if not self.enabled:
            return 0.0
        return max(0.0, min(self.vset, vin - VREG_DROPOUT))

    def stamp(self, ctx) -> None:
        a, b = self.nodes
        ctx.add_vsource(b, "0", self.target(ctx.v(a)), branch=0, r=1.0 / VREG_GM)
        ctx.add_current(a, "0", -ctx.i(0))          # mirror: output current from VIN

    def accept(self, sol) -> None:
        self.overload = -sol.i(self, 0) > self.i_max

    def currents(self, sol):
        i_out = -sol.i(self, 0)                    # A delivered into VOUT
        return [i_out, -i_out]


# ---------------------------------------------------------------------------
# Small engines: PIO-lite pattern player and the USB PHY stub
# ---------------------------------------------------------------------------
class PioPattern:
    """PIO-lite: play ``words`` on a pin group, one word per ``period``.

    Bit k of each word goes to ``pins[k]``. Halfway through each word the pad
    voltages are sampled into ``samples`` as ``(t, word, [V per pin])``.
    """

    def __init__(self, pins: list[Pin], words: list[int], period: float, t0: float):
        self.bus, self.period = LogicBus(pins), float(period)
        self.samples: list[tuple[float, int, list[float]]] = []
        self._acts = []
        for k, w in enumerate(words):
            tk = t0 + k * period
            self._acts.append((tk, lambda sol, w=w: self.bus.drive(w)))
            self._acts.append((tk + 0.5 * period, lambda sol, w=w: self._probe(sol, w)))
        self._acts.append((t0 + len(words) * period, lambda sol: None))
        self.busy = True

    def _probe(self, sol, word: int) -> None:
        self.samples.append((sol.t, word, [sol.v(p.node) for p in self.bus]))

    def poll(self, t: float, sol) -> float | None:
        eps = 1e-15 + 1e-9 * self.period
        while self._acts and self._acts[0][0] <= t + eps:
            self._acts.pop(0)[1](sol)
        if not self._acts:
            self.busy = False
            return None
        return self._acts[0][0]


class UsbPhy:
    """USB PHY stub: pull resistors on D+/D-, line state, host enumeration.

    Device mode: 1.5 k pull-up on D+ (full speed). Host mode: 15 k pull-downs
    on both lines; a device's pull-up then shows as J (full speed) or K (low
    speed) through the board's series resistors and mux.
    """

    def __init__(self, dp: Pin | None, dm: Pin | None):
        self.dp, self.dm, self.mode = dp, dm, None

    @staticmethod
    def _pull(pin: Pin | None, pull: str | None, r: float) -> None:
        if pin is not None:
            pin.r_pull = float(r)
            pin.set_pull(pull)
            pin._changed = True           # r_pull change needs a re-stamp

    def device(self) -> None:
        self.mode = "device"
        self._pull(self.dp, "up", USB_PULLUP_R)
        self._pull(self.dm, None, USB_PULLDOWN_R)

    def host(self) -> None:
        self.mode = "host"
        self._pull(self.dp, "down", USB_PULLDOWN_R)
        self._pull(self.dm, "down", USB_PULLDOWN_R)

    def off(self) -> None:
        self.mode = None
        self._pull(self.dp, None, USB_PULLDOWN_R)
        self._pull(self.dm, None, USB_PULLDOWN_R)

    def line_state(self) -> str:
        """``"SE0"``, ``"J"`` (D+ high), ``"K"`` (D- high) or ``"SE1"``, from the last read."""
        if self.dp is None or self.dm is None:
            return "SE0"
        return {(0, 0): "SE0", (1, 0): "J", (0, 1): "K", (1, 1): "SE1"}[
            (self.dp.value or 0, self.dm.value or 0)]

    def attached_speed(self) -> str | None:
        """Host mode: ``"full"``, ``"low"`` or None from the line state."""
        if self.mode != "host":
            return None
        return {"J": "full", "K": "low"}.get(self.line_state())

    @staticmethod
    def find_devices(circuit) -> list:
        """Parts in ``circuit`` that offer ``usb_enumerate()`` (hub/device models)."""
        if circuit is None:
            return []
        return [p for p in circuit.parts.values() if callable(getattr(p, "usb_enumerate", None))]


# ---------------------------------------------------------------------------
# GPIO state
# ---------------------------------------------------------------------------
@dataclass
class GpioState:
    """Per-GPIO control registers (IO_BANK0 CTRL + PADS_BANK0 + SIO)."""
    func: int = FUNC_NULL
    oe: bool = False
    out: int = 0
    ie: bool = True
    pull: str | None = "down"
    drive_mA: int = P["drive_default_mA"]


class RP2040(Behavioral):
    """Behavioral RP2040. ``pins`` maps package pin number -> (pin name, node)."""

    def __init__(self, ref: str, pins: dict[str, tuple[str, str]], p: dict | None = None):
        super().__init__(ref, ())
        self.p = p or P
        named: dict[str, list[tuple[int, str]]] = {}
        for num, (name, node) in pins.items():
            named.setdefault(clean_pin_name(name), []).append((int(num), node))
        self._named = named
        self.iovdd = sorted(named.get("IOVDD", []))
        if not self.iovdd:
            raise ValueError(f"{ref}: no IOVDD pin")
        node1 = lambda n, d=None: named[n][0][1] if n in named else d  # noqa: E731
        self.dvdd = node1("DVDD")
        self.usb_vdd = node1("USB_VDD", self.iovdd[0][1])
        self._pins: list[Pin] = []
        self.gpio: list[Pin | None] = [None] * 30
        self.state = [GpioState() for _ in range(30)]
        for k in range(30):
            if f"GPIO{k}" in named:
                num, node = named[f"GPIO{k}"][0]
                self.gpio[k] = self._pin(f"GPIO{k}", node, num, pull="down")
        self.pads: dict[str, Pin] = {}
        pulls = {"QSPI_SS": "up" if self.p.get("QSPI_SS_pullup", True) else None,
                 "QSPI_SCLK": "down", "RUN": "up" if self.p.get("RUN_pullup", True) else None}
        for name in ("QSPI_SS", "QSPI_SCLK", "QSPI_SD0", "QSPI_SD1", "QSPI_SD2", "QSPI_SD3",
                     "SWCLK", "SWDIO", "RUN"):
            if name in named:
                num, node = named[name][0]
                self.pads[name] = self._pin(name, node, num, pull=pulls.get(name))
        for name in ("USB_DP", "USB_DM"):
            if name in named:
                self.pads[name] = self._pin(name, named[name][0][1], None, vdd=self.usb_vdd)
        self.usb = UsbPhy(self.pads.get("USB_DP"), self.pads.get("USB_DM"))
        # supply parts
        self._loads: list[SupplyLoad] = []
        self.core_load = self._load("core", self.dvdd, P["DVDD_nom"]) if self.dvdd else None
        self.io_load = self._load("io", self.iovdd[0][1], 3.3)
        self.usb_load = self._load("usb", self.usb_vdd, 3.3)
        adc = node1("ADC_AVDD")
        self.adc_load = self._load("adc", adc, 3.3) if adc else None
        vin, vout = node1("VREG_VIN"), node1("VREG_VOUT")
        self.vreg = CoreRegulator(f"{ref}.vreg", vin, vout) if vin and vout else None
        # behaviour state
        self.xosc_ok = True
        self.sys_clk = 125e6
        self.vcore = P["vreg_vout_default"]
        self.log: list[tuple[float, str]] = []
        self.warnings: list[str] = []
        self._fw_factory: Callable[[], object] | None = None
        self._reset_state()

    # ---- construction helpers -----------------------------------------------
    def _pin(self, label, node, num, pull=None, vdd=None) -> Pin:
        if vdd is None:      # nearest IOVDD pad by package pin number
            vdd = min(self.iovdd, key=lambda x: abs(x[0] - num) if num else 0)[1]
        pin = Pin(f"{self.name}.{label}", node, vdd=vdd, pull=pull)
        self._pins.append(pin)
        return pin

    def _load(self, label, node, v_nom) -> SupplyLoad:
        ld = SupplyLoad(f"{self.name}.I_{label}", node, v_nom)
        self._loads.append(ld)
        return ld

    @classmethod
    def from_component(cls, comp, node: Callable[[str], str] | None = None, p=None) -> "RP2040":
        """Build from a ``sim.netlist.Component``; ``node(pin_number)`` defaults to the net name."""
        node = node or (lambda num: comp.pins[num].net or f"{comp.ref}.nc{num}")
        return cls(comp.ref, {n: (pp.name, node(n)) for n, pp in comp.pins.items()
                              if clean_pin_name(pp.name) not in ("GND", "TESTEN")}, p)

    def subparts(self) -> list[Part]:
        return [*self._pins, *self._loads, *([self.vreg] if self.vreg else [])]

    def stamp(self, ctx) -> None:   # pragma: no cover - parent of subparts is not stamped
        pass

    # ---- reset / power ----------------------------------------------------------
    def _reset_state(self) -> None:
        self.mode = "off"
        self.now = 0.0
        self.boot: dict = {}
        self._timers: list[tuple[float, Callable]] = []
        self._engines: dict = {}           # engine -> next time
        self._spi_cache: dict = {}
        self.spi_cfg = {0: None, 1: None}  # inst -> {"baud", "mode"}
        self.pio_claimed: set[tuple[int, int]] = set()
        self._fw = None
        self._fw_wait = None
        self.fw_done = False
        self.fw_result = None
        self.fw_error: str | None = None
        self._starts = 0

    def note(self, t: float, text: str) -> None:
        """Log ``text`` on the chip and in the circuit event log."""
        self.log.append((t, text))
        ckt = getattr(self, "circuit", None)
        if ckt is not None:
            ckt.note(t, f"{self.name}: {text}")

    def init(self, sol, uic: bool) -> None:
        self._halt(0.0, None)
        self.log = []

    def _halt(self, t: float, why: str | None, mode: str = "off") -> None:
        """Stop everything: firmware, engines, pads released, PHY off."""
        if self._fw is not None:
            self._fw.close()
        fw = self._fw_factory
        self._reset_state()
        self._fw_factory = fw
        self.mode = mode
        for k, pin in enumerate(self.gpio):
            if pin is not None:
                pin.release()
                pin.set_pull("down")
                pin.set_strength(P["rout_high"][4], P["rout_low"][4])
        for name, pin in self.pads.items():
            pin.release()
        self.usb.off()
        if self.vreg:
            self.vreg.vset = P["vreg_vout_default"]
        self.vcore, self.sys_clk = P["vreg_vout_default"], 125e6
        self._set_currents()
        if why:
            self.note(t, why)

    def _powered(self, sol) -> bool:
        v_io = sol.v(self.iovdd[0][1])
        v_dv = sol.v(self.dvdd) if self.dvdd else self.vcore
        thr = P["bod_threshold"] if self.mode not in ("off",) else P["por_threshold"]
        return v_io >= P["IOVDD_min"] and v_dv >= thr

    def _set_currents(self) -> None:
        """Update the supply loads for the present mode, clock and activity."""
        m = self.mode
        if m == "off":
            core = 0.0
        elif m == "reset":
            core = I_RESET_mA * 1e-3
        elif m in ("boot", "usb_boot"):
            core = P["I_DVDD_bootsel_mA"] * 1e-3
        else:
            busy = 1.0 if self._fw is not None and not self._sleeping() else SLEEP_FACTOR
            dyn = P["I_DVDD_per_MHz_mA"] * self.sys_clk / 1e6 * (self.vcore / 1.1) ** 2
            core = (P["I_DVDD_dormant_mA"] + dyn * busy) * 1e-3
        if self.core_load:
            self.core_load.set_current(core)
        on = m != "off"
        self.io_load.set_current(P["I_IOVDD_static_mA"] * 1e-3 if on else 0.0)
        self.usb_load.set_current(P["I_USB_VDD_mA"] * 1e-3 if on and self.usb.mode else 0.0)
        if self.adc_load:
            self.adc_load.set_current(P["I_ADC_AVDD_mA"] * 1e-3 if on else 0.0)

    def _sleeping(self) -> bool:
        w = self._fw_wait
        return isinstance(w, (int, float)) or (isinstance(w, Wait) and w.cond is None)

    # ---- solver hooks ---------------------------------------------------------
    def sample(self, t: float, sol) -> float | None:
        self.now, self._sol = t, sol
        if not self._powered(sol):
            if self.mode != "off":
                self._halt(t, "power lost: in reset")
            return None
        run = self.pads.get("RUN")
        if run is not None and run.read(sol) == 0:
            if self.mode != "reset":
                self._halt(t, "RUN low: held in reset", mode="reset")
            return None
        if self.mode in ("off", "reset"):
            self._release_reset(t)
        for pin in self._pins:
            pin.read(sol)
        for _ in range(100):
            starts = self._starts
            due = [x for x in self._timers if x[0] <= t + 1e-15]
            self._timers = [x for x in self._timers if x[0] > t + 1e-15]
            for _, fn in due:
                fn(t)
            for eng in list(self._engines):
                prev = self._engines[eng]
                nxt = eng.poll(t, sol)
                if nxt is None and not eng.busy:
                    del self._engines[eng]
                else:
                    keep = prev if prev is not None and prev > t else None
                    self._engines[eng] = nxt if keep is None or nxt is None else min(keep, nxt)
            self._run_firmware(t)
            if self._starts == starts and not any(x[0] <= t + 1e-15 for x in self._timers):
                break
        self._set_currents()
        cands = [x[0] for x in self._timers] + [n for n in self._engines.values() if n]
        w = self._fw_wait
        if isinstance(w, (int, float)):
            cands.append(float(w))
        elif isinstance(w, Wait) and w.until is not None:
            cands.append(w.until)
        cands = [c for c in cands if c > t]
        return min(cands) if cands else None

    def update(self, t: float) -> bool:
        changed, self._restamp = getattr(self, "_restamp", False), False
        for part in (*self._pins, *self._loads):
            if isinstance(part, Pin):
                changed |= part.take_changed()
            elif part.changed:
                part.changed, changed = False, True
        return changed

    # ---- timers and engines ---------------------------------------------------
    def after(self, dt: float, fn: Callable[[float], None]) -> None:
        """Run ``fn(t)`` ``dt`` seconds from now (chip-internal timer)."""
        self._timers.append((self.now + dt, fn))
        self._starts += 1

    def start_engine(self, eng) -> object:
        """Register an engine (SpiMaster / PioPattern) so ``sample`` polls it."""
        self._engines[eng] = None
        self._starts += 1
        return eng

    # ---- bootrom ----------------------------------------------------------------
    def _release_reset(self, t: float) -> None:
        self.mode = "boot"
        self.boot = {"t_reset": t}
        self.note(t, "reset released, bootrom running")
        self.after(T_BOOTSEL_SAMPLE, self._bootsel_check)

    def _bootsel_check(self, t: float) -> None:
        ss = self.pads.get("QSPI_SS")
        low = ss is not None and ss.value == 0
        self.boot.update(bootsel=low, qspi_ss_V=ss.voltage if ss else None)
        if ss is not None and ss.indeterminate:
            self.warnings.append(f"QSPI_SS indeterminate ({ss.voltage:.2f} V) at BOOTSEL sample")
        if low:
            self.note(t, f"BOOTSEL: QSPI_SS low ({ss.voltage:.2f} V) -> USB boot")
            self._enter_usb_boot(t, "BOOTSEL held")
        else:
            self._flash_boot(t)

    def _enter_usb_boot(self, t: float, why: str) -> None:
        self.boot["mode_reason"] = why
        if not self.xosc_ok:
            self.mode = "usb_boot"
            self.note(t, "USB boot: XOSC not running (crystal load wrong), USB cannot start")
            return
        def ready(tt):
            self.mode = "usb_boot"
            self.usb.device()
            self.note(tt, "USB boot mode: D+ pull-up on (RPI-RP2 mass storage)")
        self.after(P["xosc_startup_delay_ms"] * 1e-3, ready)

    def _flash_boot(self, t: float) -> None:
        pd = self.pads
        need = ("QSPI_SS", "QSPI_SCLK", "QSPI_SD0", "QSPI_SD1")
        if any(n not in pd for n in need):
            self._enter_usb_boot(t, "QSPI pads missing")
            return
        for n in ("QSPI_SD2", "QSPI_SD3"):    # WP# / HOLD# high in SPI mode [est]
            if n in pd:
                pd[n].drive(1)
        spi = SpiMaster(pd["QSPI_SCLK"], pd["QSPI_SD0"], pd["QSPI_SD1"], pd["QSPI_SS"],
                        freq=FLASH_BOOT_HZ)
        self.boot["flash_spi"] = spi

        def got_boot2(rx):
            self.boot["boot2"] = bytes(rx[4:8])
            self.after(T_APP_START, self._start_app)

        def got_jedec(rx):
            jid = bytes(rx[1:4])
            self.boot["jedec"] = jid
            self.note(self.now, f"flash JEDEC ID {jid.hex(' ').upper()}")
            if jid in (b"\xff\xff\xff", b"\x00\x00\x00") or len(jid) < 3:
                self._enter_usb_boot(self.now, "flash not responding")
                return
            self.after(T_FLASH_GAP, lambda tt: self.start_engine(spi).start(
                tt, b"\x03\x00\x00\x00" + b"\0" * 4, done=got_boot2))

        self.start_engine(spi)
        spi.start(t, b"\x9f\x00\x00\x00", done=got_jedec)

    def _start_app(self, t: float) -> None:
        self.mode = "app"
        pd = self.pads
        pd["QSPI_SS"].drive(1)
        self.note(t, "boot2 done, application running")
        if self._fw_factory is None:
            self.note(t, "no firmware loaded: core idles")
        else:
            self._fw, self._fw_wait = self._fw_factory(), None

    # ---- firmware -----------------------------------------------------------------
    def load_firmware(self, factory: Callable[[], object] | None) -> None:
        """Set ``factory() -> generator`` run at every boot into the application."""
        self._fw_factory = factory
        if factory is not None and self.mode == "app" and self._fw is None:
            self._fw, self._fw_wait = factory(), None

    def _ready(self, t: float) -> bool:
        w = self._fw_wait
        if w is None:
            return True
        if isinstance(w, (int, float)):
            return t >= w - 1e-15
        if isinstance(w, Wait):
            return (w.until is not None and t >= w.until - 1e-15) or \
                   (w.cond is not None and bool(w.cond()))
        return bool(w())

    def _run_firmware(self, t: float) -> None:
        n = 0
        while self._fw is not None and self._ready(t):
            n += 1
            if n > 100000:
                self._fw_fail(t, "firmware loops without waiting")
                return
            try:
                self._fw_wait = self._fw.send(None)
            except StopIteration as stop:
                self._fw, self._fw_wait, self.fw_done = None, None, True
                self.fw_result = stop.value
                self.note(t, "firmware returned")
            except Exception as exc:     # report, do not crash the solver
                self._fw_fail(t, f"{type(exc).__name__}: {exc}")

    def _fw_fail(self, t: float, msg: str) -> None:
        self._fw, self._fw_wait, self.fw_error = None, None, msg
        self.note(t, f"firmware error: {msg}")

    # ---- GPIO (called by sim.firmware.api) -----------------------------------------
    def _gpio(self, k: int) -> Pin:
        if not 0 <= k < 30:
            raise ValueError(f"GPIO{k} does not exist")
        pin = self.gpio[k]
        if pin is None:
            raise ValueError(f"GPIO{k} pad not bound to a node")
        return pin

    def _apply(self, k: int) -> None:
        st, pin = self.state[k], self._gpio(k)
        if st.func == FUNC_SIO:
            pin.drive(st.out if st.oe else None)
        elif st.func == FUNC_NULL:
            pin.release()

    def gpio_set_function(self, k: int, func: int) -> None:
        pin = self._gpio(k)
        self.state[k].func = func
        if func not in (FUNC_SIO, FUNC_NULL):
            pin.release()           # the peripheral drives it from its first use
        self._spi_cache.clear()
        self._apply(k)

    def gpio_set_dir(self, k: int, out: bool) -> None:
        self.state[k].oe = bool(out)
        self._apply(k)

    def gpio_put(self, k: int, value: int) -> None:
        self.state[k].out = int(bool(value))
        self._apply(k)

    def gpio_get(self, k: int) -> int:
        pin, st = self._gpio(k), self.state[k]
        if not st.ie:
            return 0
        if pin.indeterminate:
            self.warnings.append(f"t={self.now:.6g}: GPIO{k} read at {pin.voltage:.2f} V "
                                 f"(between VIL and VIH)")
        return int(pin.value or 0)

    def gpio_set_pulls(self, k: int, up: bool, down: bool) -> None:
        self.state[k].pull = "up" if up else ("down" if down else None)
        self._gpio(k).set_pull(self.state[k].pull)

    def gpio_set_drive_strength(self, k: int, mA: int) -> None:
        if mA not in P["rout_high"]:
            raise ValueError(f"drive strength must be one of {P['drive_mA']} mA")
        self.state[k].drive_mA = mA
        self._gpio(k).set_strength(P["rout_high"][mA], P["rout_low"][mA])

    def gpio_set_input_enabled(self, k: int, en: bool) -> None:
        self.state[k].ie = bool(en)

    def pad_voltage(self, k: int) -> float:
        """Sim-only probe: voltage on GPIO ``k`` at the last solver point."""
        return self._gpio(k).voltage

    # ---- SPI peripheral ---------------------------------------------------------------
    def spi_init(self, inst: int, baud: float, mode: int = 0) -> float:
        real = spi_baud(baud)
        self.spi_cfg[inst] = {"baud": real, "mode": mode}
        self._spi_cache.clear()
        return real

    def spi_pins(self, inst: int) -> dict[str, int]:
        """``{role: gpio}`` for GPIOs in function SPI on instance ``inst`` (first wins)."""
        out: dict[str, int] = {}
        for k in range(30):
            if self.state[k].func == FUNC_SPI and self.gpio[k] is not None:
                i, role = spi_role(k)
                if i == inst:
                    out.setdefault(role, k)
        return out

    def spi_transfer(self, inst: int, data: bytes) -> SpiMaster:
        """Start a full-duplex transfer on SPI``inst``; returns the busy engine."""
        cfg = self.spi_cfg.get(inst)
        if cfg is None:
            raise RuntimeError(f"spi{inst} used before spi_init")
        roles = self.spi_pins(inst)
        if "SCK" not in roles:
            raise RuntimeError(f"spi{inst}: no GPIO in SPI function has the SCK role "
                               f"(set: {roles})")
        key = (inst, tuple(sorted(roles.items())), cfg["baud"], cfg["mode"])
        eng = self._spi_cache.get(key)
        if eng is None:
            g = lambda r: self.gpio[roles[r]] if r in roles else None  # noqa: E731
            eng = SpiMaster(g("SCK"), g("TX"), g("RX"), None, freq=cfg["baud"], mode=cfg["mode"])
            eng.roles = roles
            self._spi_cache = {key: eng}
        self.start_engine(eng)
        eng.start(self.now, data)
        return eng

    # ---- PIO-lite ------------------------------------------------------------------------
    def pio_claim(self, pio: int, sm: int) -> None:
        if (pio, sm) in self.pio_claimed:
            raise RuntimeError(f"pio{pio} sm{sm} already claimed")
        if pio not in (0, 1) or sm not in range(4):
            raise ValueError("pio must be 0/1 and sm 0..3")
        self.pio_claimed.add((pio, sm))

    def pio_gpio_init(self, pio: int, k: int) -> None:
        self.gpio_set_function(k, FUNC_PIO0 if pio == 0 else FUNC_PIO1)

    def _pio_pins(self, pio: int, gpios: list[int | None]) -> list[Pin | None]:
        want = FUNC_PIO0 if pio == 0 else FUNC_PIO1
        out = []
        for k in gpios:
            if k is None:
                out.append(None)
                continue
            if self.state[k].func != want:
                raise RuntimeError(f"GPIO{k} is not in PIO{pio} function")
            out.append(self._gpio(k))
        return out

    def pio_spi(self, pio: int, sck: int, mosi: int, miso: int, cs: int | None,
                freq: float, mode: int = 0) -> SpiMaster:
        """A bit-banged SPI master on any PIO pins (PSRAM driver style)."""
        p = self._pio_pins(pio, [sck, mosi, miso, cs])
        return SpiMaster(p[0], p[1], p[2], p[3], freq=freq, mode=mode)

    def pio_pattern(self, pio: int, gpios: list[int], words: list[int],
                    period: float) -> PioPattern:
        """Play ``words`` on ``gpios`` (bit k -> gpios[k]) and start it now."""
        eng = PioPattern(self._pio_pins(pio, gpios), list(words), period, self.now)
        return self.start_engine(eng)

    # ---- clocks / regulator ------------------------------------------------------------
    def set_sys_clock(self, hz: float) -> None:
        if hz > P["sys_clk_max"] and self.vcore < 1.15:
            self.warnings.append(f"sys_clk {hz / 1e6:.0f} MHz above {P['sys_clk_max'] / 1e6:.0f} "
                                 f"MHz at VREG {self.vcore:.2f} V (PicoDVI uses 1.20 V)")
        self.sys_clk = float(hz)

    def vreg_set_voltage(self, v: float) -> None:
        lo, hi = P["vreg_vout_range"]
        if not lo <= v <= hi:
            raise ValueError(f"VREG voltage {v} V outside {lo}..{hi} V")
        self.vcore = float(v)
        if self.vreg:
            self.vreg.vset = float(v)
            self._restamp = True

    # ---- reporting ---------------------------------------------------------------------
    def supply_currents(self, sol) -> dict[str, float]:
        """Current drawn from each supply (A): pins, static loads and the regulator."""
        io = self.io_load.currents(sol)[0]
        usb = self.usb_load.currents(sol)[0]
        for pin in self._pins:
            c = pin.currents(sol)
            if len(c) > 1:
                if pin.vdd == self.usb_vdd and pin in (self.usb.dp, self.usb.dm):
                    usb += c[1]
                else:
                    io += c[1]
        out = {"IOVDD": io, "USB_VDD": usb,
               "DVDD": self.core_load.currents(sol)[0] if self.core_load else 0.0,
               "ADC_AVDD": self.adc_load.currents(sol)[0] if self.adc_load else 0.0,
               "VREG_VIN": self.vreg.currents(sol)[0] if self.vreg else 0.0}
        out["total_3V3"] = out["IOVDD"] + out["USB_VDD"] + out["ADC_AVDD"] + out["VREG_VIN"]
        return out


# ---------------------------------------------------------------------------
# Crystal check and registry hook
# ---------------------------------------------------------------------------
def crystal_check(board, xin_net: str = "Net-(U1-XIN)", spec: dict | None = None) -> dict:
    """Pierce load of Y1 from the board caps; ``ok`` if CL is within 0.5..2x spec
    and the pulling stays inside USB full-speed's +/-2500 ppm (USB 2.0 sec 7.1.11).

    ``board`` is a ``sim.netlist.Board``.
    """
    spec = spec or params.ABM8_272
    from sim.parts.passive import Crystal
    from sim.registry import parse_value
    xtal = next((c for c in board.components.values()
                 if c.lib_id.startswith("Device:Crystal")
                 and any(p.net == xin_net for p in c.pins.values())), None)
    if xtal is None:
        return {"ok": False, "reason": f"no crystal on {xin_net}"}
    ends = [xtal.pins[n].net for n in ("1", "3" if "3" in xtal.pins else "2")]
    caps = []
    for net in ends:
        cs = [parse_value(c.value) for c in board.components.values()
              if c.lib_id.startswith("Device:C")
              and {p.net for p in c.pins.values()} == {net, "GND"}]
        caps.append(sum(cs))
    cl = Crystal.load_capacitance(caps[0], caps[1], spec.get("stray_pF", 3.0) * 1e-12) \
        if all(caps) else spec.get("stray_pF", 3.0) * 1e-12
    xt = Crystal(xtal.ref, "a", "b", f=spec["f"], esr=spec["ESR_max"], c0=spec["C0"],
                 cl=spec["CL"])
    ppm = xt.pulling_ppm(cl)
    ok = 0.5 * spec["CL"] <= cl <= 2.0 * spec["CL"] and abs(ppm) <= 2500
    return {"ok": ok, "crystal": xtal.ref, "C1": caps[0], "C2": caps[1], "CL_eff": cl,
            "CL_spec": spec["CL"], "pulling_ppm": ppm}


@register(name="rp2040", lib_id="MCU_RaspberryPi:RP2040*", priority=10)
def make_rp2040(b):
    """Registry factory: U1 on its pad nodes."""
    return RP2040.from_component(b.comp, node=b.node, p=b.params)


def find_rp2040(circuit) -> RP2040 | None:
    """First RP2040 model in ``circuit``."""
    return next((p for p in circuit.parts.values() if isinstance(p, RP2040)), None)


__all__ = ["RP2040", "GpioState", "SupplyLoad", "CoreRegulator", "PioPattern", "UsbPhy",
           "Wait", "spi_role", "spi_baud", "clean_pin_name", "crystal_check", "find_rp2040",
           "FUNC_SPI", "FUNC_SIO", "FUNC_PIO0", "FUNC_PIO1", "FUNC_NULL", "FUNC_USB"]
