"""USB mux scenario: GPIO22 -> FSUSB42 SEL routes the RP2040 USB to J1 or to the hub.

Board: the full board from ``board.json`` (copper on), with the U5 FE1.1s and
U6 FSUSB42 models from the registry. U1-U4 are replaced by stubs here so the
scenario does not depend on the other chip models:

* +3V3 is an ideal 3.3 V tie on the U4 output pad (the LDO is checked in the
  power scenarios).
* RP2040 GPIO22 is a :class:`~sim.parts.digital.Pin` on U1 pad 34 (4 mA
  drive, internal pull-down 65 k enabled, as at reset: PADS_BANK0 PDE=1).
* The RP2040 USB PHY is a :class:`~sim.chips.periph.UsbPort` on U1 pads
  47/46: ``"device"`` in BOOTSEL/flash mode (1.5 k on D+), ``"host"`` in game
  mode (15 k pull-downs).
* A PC on the USB-C cable (:class:`~sim.chips.periph.UsbCHost`) supplies VBUS
  and is a USB host; gamepads sit on J8 and J9.

Steps (each solved with :func:`~sim.chips.periph.settle_dc`):

1. ``reset``: GPIO22 released; the R30 100 k pull-down (and the pad pull-down)
   must give SEL low -> route HSD1 -> the PC sees the RP2040.
2. ``game``: firmware drives GPIO22 high and starts the USB host -> route HSD2
   -> the RP2040 sees the hub, the hub enumerates both gamepads.
3. ``flash``: GPIO22 low again, PHY back to device -> PC sees the RP2040, the
   gamepads are deconfigured.

Run: ``py -3.12 -m sim.scenarios.usb_mux``.
"""

from __future__ import annotations

import sys

from sim import params
from sim.board_sim import build_board
from sim.chips.periph import USB, UsbCHost, UsbGamepad, UsbPort, settle_dc
from sim.parts.digital import Pin

STUBBED = ("U1", "U2", "U3", "U4")
#: Nets modelled from copper by default (USB data, mux SEL and the supply path).
#: GND stays one ideal node: its pour star adds ~150 nodes for micro-volt drops.
USB_COPPER = {"Net-(F1-Pad1)", "+5V", "/VBUS1", "/VBUS2", "+3V3", "/USB_SEL", "/USB_DP",
              "/USB_DM", "/USB_MCU_DP", "/USB_MCU_DM", "Net-(U1-USB_DP)", "Net-(U1-USB_DM)",
              "Net-(U5-DPU)", "Net-(U5-DMU)", "/USB1_DP_C", "/USB1_DM_C", "/USB2_DP_C",
              "/USB2_DM_C"}
RP = params.RP2040


def _chk(name, ok, detail="", warn=False):
    return {"name": name, "status": "PASS" if ok else ("WARN" if warn else "FAIL"),
            "detail": detail}


def build(board=None, skip=(), copper=None, i_pad=0.100, gpio22_pull="down", pads=(1, 2)):
    """Build the board plus stubs. Returns ``(sim, parts dict)``."""
    sim = build_board(board, skip=set(STUBBED) | set(skip),
                      copper=USB_COPPER if copper is None else copper)
    sim.tie(sim.node("U4", "3"), 3.3, "LDO_STUB")
    hub = sim.circuit.parts.get("U5")
    mux = sim.circuit.parts.get("U6")
    gp = Pin("U1.GPIO22", sim.node("U1", "34"), vdd=3.3, pull=gpio22_pull,
             r_pull=RP["pull_typ_R"])
    phy = UsbPort("U1.USB", sim.node("U1", "47"), sim.node("U1", "46"), "device",
                  candidates=[hub] if hub else [])
    pc = UsbCHost("PC", sim.ext("J1", "VBUS"), sim.ext("J1", "GND"), sim.ext("J1", "D+"),
                  sim.ext("J1", "D-"), sim.ext("J1", "CC1"), sim.ext("J1", "CC2"),
                  candidates=[phy] + ([hub] if hub else []))
    gamepads = []
    for k in pads:
        j = {1: "J8", 2: "J9"}[k]
        gamepads.append(UsbGamepad(f"PAD{k}", sim.ext(j, "VBUS"), sim.ext(j, "D+"),
                                   sim.ext(j, "D-"), sim.ext(j, "GND"), i_active=i_pad))
    if hub is not None:
        hub.port_devices = list(gamepads)
    for part in (gp, phy, pc, *gamepads):
        sim.add(part)
    return sim, {"gpio22": gp, "phy": phy, "pc": pc, "hub": hub, "mux": mux,
                 "pads": gamepads}


def _snapshot(sim, x, op) -> dict:
    mux, hub, pc, phy = x["mux"], x["hub"], x["pc"], x["phy"]
    out = {
        "v_sel": op.v(sim.node("U6", "2")) if mux else None,
        "route": mux.route if mux else None,
        "sel_indeterminate": mux.sel_indeterminate if mux else None,
        "pc_sees": pc.port.device.name if pc.port.device else None,
        "pc_dp_V": op.v(sim.ext("J1", "D+")),
        "rp2040_sees": phy.device.name if phy.device else None,
        "rp2040_dp_V": op.v(phy.dp_pin.node),
        "cc_V": pc.cc_voltages(op), "cc_ok": pc.cc_ok(op),
        "vbus_in_A": pc.current(op), "+5V": op.v("+5V"),
        "ldo_stub_A": -op.i("LDO_STUB"),
        "hub": hub.status() if hub else None,
        "hub_I_A": hub.load.currents(op)[0] if hub else 0.0,
        "pads": {g.name: {"configured": g.configured, "I_A": g.current(op),
                          "VBUS_V": g.v_bus} for g in x["pads"]},
    }
    if mux and mux.route:
        sw = mux.sw[(mux.route, "+")]
        i = sw.currents(op)[0]
        out["mux_dp_drop_V"] = op.vd(*sw.nodes)
        out["mux_dp_I_A"] = i
        out["mux_dp_R_ohm"] = op.vd(*sw.nodes) / i if abs(i) > 1e-9 else None
    return out


def run(board=None, skip=(), copper=None, i_pad=0.100, gpio22_pull="down",
        verbose=False) -> dict:
    """Run the three steps and return ``{"scenario", "passed", "checks", "steps"}``."""
    sim, x = build(board, skip, copper, i_pad, gpio22_pull)
    gp, phy = x["gpio22"], x["phy"]
    steps, checks = {}, []

    gp.release(); phy.set_role("device")
    op = settle_dc(sim.circuit)
    s = steps["reset"] = _snapshot(sim, x, op)
    checks.append(_chk("reset: SEL defaults low", s["route"] == "HSD1" and
                       not s["sel_indeterminate"],
                       f"SEL {s['v_sel']:.3f} V, route {s['route']}, "
                       f"indeterminate={s['sel_indeterminate']}"))
    checks.append(_chk("reset: PC on USB-C sees the RP2040", s["pc_sees"] == "U1.USB",
                       f"PC sees {s['pc_sees']}, J1 D+ {s['pc_dp_V']:.2f} V"))
    checks.append(_chk("USB-C CC (5.1k Rd) in default-power vRd window", s["cc_ok"],
                       "CC " + ", ".join(f"{v:.3f} V" for v in s["cc_V"])))

    gp.drive(1); phy.set_role("host")
    op = settle_dc(sim.circuit)
    s = steps["game"] = _snapshot(sim, x, op)
    hub = s["hub"] or {}
    checks.append(_chk("game: GPIO22 high routes to hub", s["route"] == "HSD2",
                       f"SEL {s['v_sel']:.3f} V, route {s['route']}"))
    checks.append(_chk("game: RP2040 host sees the FE1.1s", s["rp2040_sees"] == "U5",
                       f"RP2040 sees {s['rp2040_sees']}, D+ {s['rp2040_dp_V']:.2f} V"))
    checks.append(_chk("game: PC no longer sees a device", s["pc_sees"] is None,
                       f"PC sees {s['pc_sees']}"))
    for name, pad in s["pads"].items():
        checks.append(_chk(f"game: {name} enumerated through the hub", pad["configured"],
                           f"VBUS {pad['VBUS_V']:.3f} V, {pad['I_A'] * 1e3:.1f} mA"))
        checks.append(_chk(f"game: {name} VBUS >= {params.USB_A_RECEPTACLE['vbus_min_at_port']} V",
                           pad["VBUS_V"] >= params.USB_A_RECEPTACLE["vbus_min_at_port"],
                           f"{pad['VBUS_V']:.3f} V"))
    if s.get("mux_dp_R_ohm") is not None:
        checks.append(_chk("game: mux D+ on-resistance as modelled",
                           abs(s["mux_dp_R_ohm"] - x["mux"].r_on) < 0.05,
                           f"{s['mux_dp_R_ohm']:.2f} ohm at {s['mux_dp_I_A'] * 1e3:.3f} mA"))
    checks.append(_chk("FE1.1s straps not floating", not hub.get("strap_floating"),
                       "; ".join(hub.get("strap_floating", [])) or "ok"))
    checks.append(_chk("FE1.1s Rev B power-pin config", not hub.get("config_issues"),
                       "; ".join(hub.get("config_issues", [])) or "ok"))

    gp.drive(0); phy.set_role("device")
    op = settle_dc(sim.circuit)
    s = steps["flash"] = _snapshot(sim, x, op)
    checks.append(_chk("flash: GPIO22 low routes back to J1",
                       s["route"] == "HSD1" and s["pc_sees"] == "U1.USB",
                       f"route {s['route']}, PC sees {s['pc_sees']}"))
    checks.append(_chk("flash: gamepads deconfigured",
                       not any(p["configured"] for p in s["pads"].values())))

    out = {"scenario": "usb_mux", "passed": all(c["status"] != "FAIL" for c in checks),
           "checks": checks, "steps": steps, "events": list(sim.circuit.log)}
    if verbose:
        print(format_result(out))
    return out


def format_result(res: dict) -> str:
    lines = [f"== {res['scenario']}: {'PASS' if res['passed'] else 'FAIL'}"]
    for c in res["checks"]:
        lines.append(f"  [{c['status']}] {c['name']}: {c['detail']}")
    for name, s in res.get("steps", {}).items():
        hub = s["hub"] or {}
        lines.append(f"  {name:6s} SEL={s['v_sel']:.3f} V route={s['route']} "
                     f"PC={s['pc_sees']} RP2040={s['rp2040_sees']} "
                     f"hub {hub.get('running')} {s['hub_I_A'] * 1e3:.1f} mA "
                     f"ports={hub.get('enumerated')} VBUS in {s['vbus_in_A'] * 1e3:.1f} mA")
    return "\n".join(lines)


def main(argv=None) -> int:
    res = run(verbose=True)
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
