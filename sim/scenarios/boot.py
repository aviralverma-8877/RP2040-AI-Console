"""Boot scenario: normal boot reads the flash JEDEC ID; BOOTSEL held -> USB boot.

Two ways to build the circuit:

* ``mini_board()`` (default, fast): U1 and U2 on their schematic nets as
  ideal nodes, plus the real R27/SW2 (BOOTSEL), SW1 (RESET) and +1V1
  capacitors from ``board.json``, built by the same registry factories as
  the full board. +3V3 is an ideal source.
* ``full_board()``: the whole board from ``sim.board_sim.build_board``
  (slower), 5 V on the USB-C plug; an ideal 3.3 V stand-in on the U4 output
  when no LDO model is registered.

Run: ``py -3.12 -m sim.scenarios.boot [--board]``
"""

from __future__ import annotations

import sys

from sim.chips.rp2040 import RP2040, crystal_check, find_rp2040
from sim.chips.w25q128 import W25Q128
from sim.netlist import load_board
from sim.parts.passive import VSource
from sim.registry import REGISTRY, Mapped, ext_node
from sim.solver import Circuit

#: Components besides U1/U2 that the boot path needs.
BOOT_REFS = ("R27", "SW2", "SW1")
T_NORMAL = 300e-6     # s: covers BOOTSEL sample + JEDEC + boot2 read at 1 MHz
T_BOOTSEL = 1.6e-3    # s: covers the 1 ms XOSC start before the USB pull-up


class MiniBoard:
    """U1 + U2 + boot straps on ideal nets. ``parts[ref]`` gives the built parts."""

    def __init__(self, board=None, v3v3: float = 3.3, flash: bool = True,
                 extra_refs: tuple[str, ...] = ()):
        self.board = board or load_board()
        comps = self.board.components
        self.circuit = Circuit()
        self.supply = self.circuit.add(VSource("V3V3", "+3V3", "GND", v3v3))
        self.u1 = self.circuit.add(RP2040.from_component(comps["U1"]))
        self.u2 = self.circuit.add(W25Q128.from_component(comps["U2"])) if flash else None
        self.parts: dict[str, list] = {}
        caps_1v1 = [r for r, c in comps.items() if c.lib_id.startswith("Device:C")
                    and {p.net for p in c.pins.values()} == {"+1V1", "GND"}]
        for ref in (*BOOT_REFS, *caps_1v1, *extra_refs):
            res = REGISTRY.build(comps[ref], lambda r, pin: comps[r].pins[pin].net)
            if isinstance(res, Mapped):
                self.parts[ref] = res.parts
                self.circuit.extend(res.parts)
        self.xtal = crystal_check(self.board)
        self.u1.xosc_ok = self.xtal["ok"]

    def button(self, ref: str):
        return self.parts[ref][0]

    def ext(self, ref: str, label: str) -> str:
        """External (plug side) node of connector ``ref`` (same as ``BoardSim.ext``)."""
        return ext_node(ref, label)

    def add(self, part):
        return self.circuit.add(part)

    def refs_on(self, nets: set[str]) -> list[str]:
        """Refs (other than U1/U2) whose every pin is on ``nets`` or a rail."""
        ok = set(nets) | {"+3V3", "GND"}
        return [r for r, c in self.board.components.items() if r not in ("U1", "U2")
                and {p.net for p in c.pins.values()} <= ok
                and {p.net for p in c.pins.values()} & set(nets)]


def full_board(copper: bool = False):
    """The full board (``BoardSim``) powered from the USB-C plug."""
    from sim.board_sim import build_board
    sim = build_board(copper=copper)
    sim.tie(sim.ext("J1", "VBUS"), 5.0, "VBUS_SRC")
    sim.add(VSource("J1_GND_RET", sim.ext("J1", "GND"), "GND", 0.0))
    if "U4" not in sim.mapped:
        sim.tie(sim.node("U4", "3"), 3.3, "LDO_STUB")
    return sim


def run_boot(bootsel: bool = False, use_board: bool = False, t_stop: float | None = None,
             firmware=None, board=None) -> dict:
    """Simulate a boot; returns ``{"mode", "jedec", "checks": [(name, ok, detail)], ...}``."""
    if use_board:
        sim = full_board()
        ckt = sim.circuit
        u1 = find_rp2040(ckt)
        sw2 = sim.parts_of("SW2")[0] if sim.parts_of("SW2") else None
        u1.xosc_ok = crystal_check(sim.board)["ok"]
    else:
        mb = MiniBoard(board)
        ckt, u1, sw2 = mb.circuit, mb.u1, mb.button("SW2")
    if u1 is None:
        return {"mode": None, "checks": [("RP2040 model present", False, "U1 unmapped")]}
    if firmware is not None:
        u1.load_firmware(firmware)
    if bootsel and sw2 is not None:
        sw2.press()
    t_stop = t_stop or (T_BOOTSEL if bootsel else T_NORMAL)
    res = ckt.transient(t_stop, 0.1e-6, method="be")
    sol = res.final
    checks = []
    jedec = u1.boot.get("jedec")
    if bootsel:
        checks.append(("BOOTSEL sampled low", u1.boot.get("bootsel") is True,
                       f"QSPI_SS = {u1.boot.get('qspi_ss_V', float('nan')):.3f} V"))
        checks.append(("USB boot mode", u1.mode == "usb_boot", f"mode={u1.mode}"))
        dp = u1.pads.get("USB_DP")
        v_dp = sol.v(dp.node) if dp else float("nan")
        checks.append(("D+ pull-up on (device attach)", u1.usb.mode == "device" and v_dp > 2.0,
                       f"D+ pad {v_dp:.2f} V"))
        checks.append(("flash not read", jedec is None, f"jedec={jedec}"))
    else:
        checks.append(("BOOTSEL sampled high", u1.boot.get("bootsel") is False,
                       f"QSPI_SS = {u1.boot.get('qspi_ss_V', float('nan')):.3f} V"))
        checks.append(("JEDEC ID EF 40 18", jedec == bytes([0xEF, 0x40, 0x18]),
                       jedec.hex(" ").upper() if jedec else "none"))
        checks.append(("application running", u1.mode == "app", f"mode={u1.mode}"))
    sup = u1.supply_currents(sol)
    checks.append(("VREG output in range",
                   0.99 <= sol.v(u1.dvdd) <= 1.21, f"DVDD {sol.v(u1.dvdd):.3f} V"))
    return {"mode": u1.mode, "jedec": jedec, "boot": dict(u1.boot), "supply": sup,
            "checks": checks, "events": res.events, "chip": u1, "result": res}


def report(out: dict, title: str) -> bool:
    print(f"== {title}")
    ok_all = True
    for name, ok, detail in out["checks"]:
        ok_all &= ok
        print(f"  {'PASS' if ok else 'FAIL'}  {name:34s} {detail}")
    s = out.get("supply") or {}
    if s:
        print(f"  supply: 3V3 {s['total_3V3'] * 1e3:.2f} mA (IOVDD {s['IOVDD'] * 1e3:.2f}, "
              f"VREG_VIN {s['VREG_VIN'] * 1e3:.2f}, USB {s['USB_VDD'] * 1e3:.2f})")
    return ok_all


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    board = "--board" in argv
    ok = report(run_boot(False, board), "normal boot")
    ok &= report(run_boot(True, board), "BOOTSEL held")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
