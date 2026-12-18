"""Static (netlist-only) design rules for the board.

Rules, each giving PASS / WARN / FAIL rows:

1. ``power``: every IC power pin is on the right rail (``POWER_PINS``),
   including the FE1.1s Rev B 3.3 V-only configuration
   (:func:`sim.chips.fe11s.rev_b_config_issues`); any other ``power_in`` pin
   must be on a power net.
2. ``floating``: CMOS inputs that must not float (``MUST_DRIVE`` plus every IC
   pin of type ``input``) see a driver, a pull resistor, a rail, a crystal or a
   documented internal pull (``INTERNAL_PULL``).
3. ``nc``: pins with a no-connect flag are really alone on their net, and pins
   named NC are unconnected (datasheet-NC power pins are in rule 1).
4. ``gpio_map``: the RP2040 GPIO map matches the firmware pin config
   (Murmulator 1 pinout as used by pico-infonesPlus HW_CONFIG 12, project.md),
   following one series resistor (the 270 ohm TMDS resistors).
5. ``pulls``: pull-up / pull-down presence and value on SEL, RUN, QSPI_SS,
   CC1/CC2 and the other strap/bus nets (``PULLS``).

Run: ``py -3.12 -m sim.scenarios.static_rules``.
"""

from __future__ import annotations

import sys

from sim import BOARD_JSON, params
from sim.chips.fe11s import rev_b_config_issues
from sim.netlist import load_board
from sim.registry import parse_value

GND = "GND"
RAILS = {"+5V", "+3V3", "+1V1", GND}

#: Expected net of every IC power pin. "NC" = must be unconnected; a tuple = any of them.
POWER_PINS = {
    # RP2040 datasheet sec 1.4 pin list / HW design guide [DS]
    "U1": {**{p: "+3V3" for p in ("1", "10", "22", "33", "42", "49")},   # IOVDD
           "43": "+3V3", "44": "+3V3", "48": "+3V3",                     # ADC_AVDD, VREG_VIN, USB_VDD
           "23": "+1V1", "50": "+1V1", "45": "+1V1",                     # DVDD, VREG_VOUT
           "57": GND, "19": GND},                                        # GND pad, TESTEN
    "U2": {"8": "+3V3", "4": GND},           # W25Q128JV VCC / GND [DS]
    "U3": {"8": "+3V3", "4": GND},           # APS6404L VDD / VSS [DS]
    "U4": {"1": "+5V", "2": GND, "3": "+3V3"},  # MCP1826S SOT-223: VIN, GND, VOUT [DS]
    "U5": {"1": GND, "21": "+3V3", "13": ("NC", "+3V3"), "12": "NC", "28": "NC",
           "20": "NC"},                      # FE1.1s Rev B 3.3 V-only (B12.8) [DS]
    "U6": {"1": "+3V3", "5": GND},           # FSUSB42 VCC / GND [DS]
    "J3": {"4": "+3V3", "6": GND},           # microSD VDD / VSS [DS]
}

#: Inputs that must be driven or pulled (reason shown in the report).
MUST_DRIVE = {
    "U5": {"22": "DRV/CHRGEN strap, no internal pull (fix list A1 d)",
           "24": "LED2/JLEDEN strap, no internal pull (fix list A1 d)",
           "17": "XRSTJ reset", "18": "VBUSM", "19": "BUSJ", "26": "OVCJ"},
    "U6": {"2": "SEL", "10": "/OE"},
    "U2": {"1": "/CS", "3": "/WP-IO2", "7": "/HOLD-IO3"},
    "U3": {"1": "/CE", "3": "SIO2 (SPI mode needs it high)", "7": "SIO3"},
    "J3": {"1": "DAT2", "2": "DAT3/CS", "8": "DAT1"},
    "U1": {"26": "RUN", "56": "QSPI_SS (BOOTSEL)"},
}
#: Pins with an internal pull, so a bare net is fine (RP2040 datasheet) [DS].
INTERNAL_PULL = {("U1", "26"): "RUN internal pull-up (params.RP2040 RUN_pullup)",
                 ("U1", "56"): "QSPI_SS internal pull-up",
                 ("U1", "24"): "SWCLK internal pull-up", ("U1", "25"): "SWDIO internal pull-up"}

#: Firmware pin config: GPIO -> (ref, pin name). Murmulator 1 / pico-infonesPlus
#: HW_CONFIG 12 as summarised in project.md and the rev 1.1 fix list [verify
#: against the infonesPlus source before a firmware build].
FIRMWARE_GPIO = {
    2: ("J3", "CLK"), 3: ("J3", "CMD"), 4: ("J3", "DAT0"), 5: ("J3", "DAT3/CD"),
    6: ("J2", "CK-"), 7: ("J2", "CK+"), 8: ("J2", "D0-"), 9: ("J2", "D0+"),
    10: ("J2", "D1-"), 11: ("J2", "D1+"), 12: ("J2", "D2-"), 13: ("J2", "D2+"),
    18: ("U3", "~{CE}"), 19: ("U3", "SCLK"), 20: ("U3", "SI/SIO0"), 21: ("U3", "SO/SIO1"),
    22: ("U6", "SEL"),
}
#: Free GPIOs per project.md (should be unconnected).
FREE_GPIO = (0, 1, 14, 15, 16, 17, 23, 24, 25, 26, 27, 28, 29)

#: Required pulls: (net, "up"/"down", (min ohm, max ohm) or None, why).
PULLS = [
    ("/USB_SEL", "down", (90e3, 110e3), "FSUSB42 SEL low at reset -> USB-C (R30 100k)"),
    ("Net-(J1-CC1)", "down", (4.59e3, 5.61e3), "Type-C sink Rd 5.1k +/-10 % (spec 4.11.1)"),
    ("Net-(J1-CC2)", "down", (4.59e3, 5.61e3), "Type-C sink Rd 5.1k +/-10 %"),
    ("/RUN", "up", None, "RUN high = run (internal pull-up accepted)"),
    ("/QSPI_SS", "up", None, "QSPI_SS high at boot = boot from flash (internal pull-up accepted)"),
    ("/PSRAM_CS", "up", None, "PSRAM CE# idle high"),
    ("Net-(U3-SIO2)", "up", None, "PSRAM SIO2 high (SPI mode)"),
    ("Net-(U3-SIO3)", "up", None, "PSRAM SIO3 high (SPI mode)"),
    ("/SD_CS", "up", None, "SD DAT3/CS pull-up (SD spec 6.3)"),
    ("/SD_MOSI", "up", None, "SD CMD pull-up"), ("/SD_MISO", "up", None, "SD DAT0 pull-up"),
    ("/SD_DAT1", "up", None, "SD DAT1 pull-up"), ("/SD_DAT2", "up", None, "SD DAT2 pull-up"),
    ("Net-(U5-XRSTJ)", "up", None, "FE1.1s reset released"),
]
INTERNAL_UP = {"/RUN": ("U1", "26"), "/QSPI_SS": ("U1", "56")}


def _row(rule, name, status, detail=""):
    return {"rule": rule, "name": name, "status": status, "detail": detail}


def _nc(pin) -> bool:
    return pin.net is None or pin.no_connect or str(pin.net).startswith("unconnected-")


def resistors_on(board, net: str) -> list[tuple[str, float, str]]:
    """``[(ref, ohm, other net)]`` for two-pin resistors with one end on ``net``."""
    out = []
    for ref, pin in board.nets.get(net, []):
        c = board.components[ref]
        if not ref.startswith("R") or len(c.pins) != 2:
            continue
        other = [p.net for n, p in c.pins.items() if n != pin]
        out.append((ref, parse_value(c.value), other[0] if other else None))
    return out


def _is_power_net(board, net: str | None) -> bool:
    return bool(net) and (net in RAILS or board.net_info.get(net, {}).get("power", False))


# ---------------------------------------------------------------------------
def rule_power(board) -> list[dict]:
    rows = []
    for ref, exp in POWER_PINS.items():
        comp = board.components.get(ref)
        if comp is None:
            rows.append(_row("power", ref, "FAIL", "component missing"))
            continue
        for pn, want in exp.items():
            pin = comp.pins.get(pn)
            got = "NC" if pin is None or _nc(pin) else pin.net
            ok = got in (want if isinstance(want, tuple) else (want,))
            rows.append(_row("power", f"{ref}.{pn} {pin.name if pin else '?'}",
                             "PASS" if ok else "FAIL", f"on {got}, expected {want}"))
        for pn, pin in comp.pins.items():
            if pn in exp or pin.type != "power_in":
                continue
            ok = _is_power_net(board, pin.net)
            rows.append(_row("power", f"{ref}.{pn} {pin.name}", "PASS" if ok else "WARN",
                             f"power_in pin on {pin.net}"))
    u5 = board.components.get("U5")
    if u5 is not None:
        issues = rev_b_config_issues({n: (p.net, p.no_connect) for n, p in u5.pins.items()})
        rows.append(_row("power", "U5 FE1.1s Rev B config", "FAIL" if issues else "PASS",
                         "; ".join(issues) or "3.3 V-only config as per Rev B"))
    return rows


def _driven(board, ref: str, pn: str) -> tuple[str, str]:
    """Is pin ``ref.pn`` driven, pulled or tied? Returns (status, how).

    A pin whose only driver is an RP2040 GPIO is WARN: the GPIO is an input
    (with the pad pull-down) from reset until the firmware configures it.
    """
    pin = board.components[ref].pins[pn]
    if (ref, pn) in INTERNAL_PULL:
        return "PASS", INTERNAL_PULL[(ref, pn)]
    if _nc(pin):
        return "FAIL", "pin unconnected (floating CMOS input)"
    if _is_power_net(board, pin.net):
        return "PASS", f"tied to {pin.net}"
    for r, ohm, other in resistors_on(board, pin.net):
        if _is_power_net(board, other):
            return "PASS", f"{r} {ohm:g} ohm to {other}"
    gpio = None
    for r2, p2 in board.nets.get(pin.net, []):
        if (r2, p2) == (ref, pn):
            continue
        c2 = board.components[r2]
        t = c2.pins[p2].type
        name2 = c2.pins[p2].name
        if r2 == "U1" and name2.startswith("GPIO"):
            gpio = f"only RP2040 {name2}: high-Z (pad pull-down) until firmware drives it"
            continue
        if r2.startswith("U") and t in ("output", "bidirectional", "power_out", "tri_state",
                                        "open_collector"):
            return "PASS", f"driven by {r2}.{p2} {name2}"
        if r2.startswith("Y"):
            return "PASS", f"crystal {r2}"
        if (r2, p2) in INTERNAL_PULL:
            return "PASS", f"{r2}.{p2}: {INTERNAL_PULL[(r2, p2)]}"
    if gpio:
        return "WARN", gpio
    return "FAIL", f"net {pin.net} has no driver or pull"


def rule_floating(board) -> list[dict]:
    rows, seen = [], set()
    for ref, pins in MUST_DRIVE.items():
        if ref not in board.components:
            continue
        for pn, why in pins.items():
            status, how = _driven(board, ref, pn)
            seen.add((ref, pn))
            rows.append(_row("floating", f"{ref}.{pn} {why}", status, how))
    for ref, comp in board.components.items():
        if not ref.startswith("U"):
            continue
        for pn, pin in comp.pins.items():
            if pin.type != "input" or (ref, pn) in seen:
                continue
            status, how = _driven(board, ref, pn)
            rows.append(_row("floating", f"{ref}.{pn} {pin.name}", status, how))
    return rows


def rule_nc(board) -> list[dict]:
    rows = []
    for ref, comp in board.components.items():
        for pn, pin in comp.pins.items():
            if pin.no_connect:
                members = board.nets.get(pin.net, []) if pin.net else []
                alone = all((r, p) == (ref, pn) for r, p in members)
                if not alone:
                    rows.append(_row("nc", f"{ref}.{pn} {pin.name}", "FAIL",
                                     f"NC flag but net {pin.net} also has {members}"))
            elif pin.name.upper() == "NC" and not _nc(pin):
                rows.append(_row("nc", f"{ref}.{pn} NC", "FAIL", f"NC pin on {pin.net}"))
    n_nc = sum(p.no_connect for c in board.components.values() for p in c.pins.values())
    if not rows:
        rows.append(_row("nc", "no-connect flags", "PASS", f"{n_nc} NC pins, all alone"))
    # Pins the datasheet wants NC (FE1.1s 12/20/28) are reported by rule_power.
    return rows


def _gpio_pin(board, n: int) -> str | None:
    for pn, pin in board.components["U1"].pins.items():
        if pin.name == f"GPIO{n}" or pin.name.startswith(f"GPIO{n}/"):
            return pn
    return None


def reach(board, net: str, hops: int = 1) -> set[tuple[str, str]]:
    """Pins reachable from ``net`` directly or through ``hops`` series resistors."""
    out, frontier, done = set(), {net}, set()
    for _ in range(hops + 1):
        nxt = set()
        for n in frontier:
            done.add(n)
            for ref, pn in board.nets.get(n, []):
                out.add((ref, pn))
                c = board.components[ref]
                if ref.startswith("R") and len(c.pins) == 2:
                    other = [p.net for q, p in c.pins.items() if q != pn][0]
                    if other and other not in done and not _is_power_net(board, other):
                        nxt.add(other)
        frontier = nxt
    return out


def rule_gpio_map(board, firmware: dict = FIRMWARE_GPIO) -> list[dict]:
    rows = []
    for g, (ref, name) in sorted(firmware.items()):
        pn = _gpio_pin(board, g)
        pin = board.components["U1"].pins.get(pn) if pn else None
        if pin is None or _nc(pin):
            rows.append(_row("gpio_map", f"GPIO{g} -> {ref} {name}", "FAIL", "GPIO unconnected"))
            continue
        hits = [(r, p) for r, p in reach(board, pin.net)
                if r == ref and board.components[r].pins[p].name == name]
        rows.append(_row("gpio_map", f"GPIO{g} -> {ref} {name}", "PASS" if hits else "FAIL",
                         f"net {pin.net}" + ("" if hits else " does not reach it")))
    used = [g for g in FREE_GPIO if (pn := _gpio_pin(board, g))
            and not _nc(board.components["U1"].pins[pn])]
    rows.append(_row("gpio_map", "free GPIOs unconnected", "PASS" if not used else "WARN",
                     f"connected: {used}" if used else f"{list(FREE_GPIO)} free"))
    return rows


def rule_pulls(board, pulls=PULLS) -> list[dict]:
    rows = []
    for net, kind, rng, why in pulls:
        if net not in board.nets:
            rows.append(_row("pulls", f"{net} pull-{kind}", "FAIL", "net missing"))
            continue
        rs = [(r, ohm, o) for r, ohm, o in resistors_on(board, net)
              if (o == GND) == (kind == "down") and _is_power_net(board, o)]
        if rs:
            r, ohm, o = rs[0]
            ok = rng is None or rng[0] <= ohm <= rng[1]
            rows.append(_row("pulls", f"{net} pull-{kind}", "PASS" if ok else "FAIL",
                             f"{r} {ohm:g} ohm to {o}; {why}"))
        elif kind == "up" and net in INTERNAL_UP:
            ref, pn = INTERNAL_UP[net]
            rows.append(_row("pulls", f"{net} pull-up", "PASS",
                             f"internal pull-up of {ref}.{pn} only; {why}"))
        else:
            rows.append(_row("pulls", f"{net} pull-{kind}", "FAIL", f"none; {why}"))
    # QSPI_SS must not have a hard pull-down (only the BOOTSEL button path)
    downs = [(r, ohm) for r, ohm, o in resistors_on(board, "/QSPI_SS") if o == GND]
    rows.append(_row("pulls", "/QSPI_SS no hard pull-down", "PASS" if not downs else "FAIL",
                     f"{downs}" if downs else "BOOTSEL only via R27 + SW2"))
    return rows


RULES = {"power": rule_power, "floating": rule_floating, "nc": rule_nc,
         "gpio_map": rule_gpio_map, "pulls": rule_pulls}


def run(board=None, verbose=False) -> dict:
    board = board or load_board(BOARD_JSON)
    rows = [r for fn in RULES.values() for r in fn(board)]
    out = {"scenario": "static_rules", "passed": all(r["status"] != "FAIL" for r in rows),
           "checks": rows,
           "fails": [r for r in rows if r["status"] == "FAIL"],
           "counts": {s: sum(r["status"] == s for r in rows) for s in ("PASS", "WARN", "FAIL")}}
    if verbose:
        print(format_result(out))
    return out


def format_result(res: dict, show_pass: bool = False) -> str:
    c = res["counts"]
    lines = [f"== static_rules: {'PASS' if res['passed'] else 'FAIL'} "
             f"({c['PASS']} pass, {c['WARN']} warn, {c['FAIL']} fail)"]
    for r in res["checks"]:
        if show_pass or r["status"] != "PASS":
            lines.append(f"  [{r['status']}] {r['rule']:8s} {r['name']}: {r['detail']}")
    return "\n".join(lines)


def main(argv=None) -> int:
    res = run()
    print(format_result(res, show_pass="-v" in (argv or sys.argv[1:])))
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
