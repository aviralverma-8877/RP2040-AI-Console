"""Scenario: PSRAM (U3) on GPIO18-21: reset, read ID, write and read back.

Built from the real schematic nets (:func:`sim.scenarios.sd_read.board_slice`
on the four PSRAM nets plus the SIO2/SIO3 pull-up nets), with the
:class:`sim.chips.aps6404l.Aps6404l` model on U3's pads and a stand-in
SPI master (PIO-lite) on U1's GPIO18-21 pads.

Sequence (after a 0 -> 3.3 V rail ramp and the 150 us power-up wait):

1. probe CE# with the host pin released (R22 must hold it high), SIO2/SIO3;
2. 0x66 / 0x99 reset;
3. 0x9F read ID -> MF ID 0x0D, KGD 0x5D;
4. 0x02 write of a test pattern in 16-byte bursts, 0x03 read back at
   33 MHz and 0x0B fast read at 50 MHz;
5. optionally one long burst at 1 MHz to show the tCEM (8 us) check.

It also checks why the PSRAM needs PIO: the RP2040 hardware SPI roles of
GPIO18-21 do not match the board wiring. Run::

    py -3.12 -m sim.scenarios.psram [--tcem] [--no-sio-pullups]
"""

from __future__ import annotations

import argparse
import sys

from sim.chips.aps6404l import Aps6404l, CMD, P as PSRAM
from sim.parts.passive import ramp
from sim.scenarios.sd_read import (HostError, SpiHost, U1_PAD, board_slice, host_on_gpios,
                                   run_until_done)

PSRAM_NETS = ("/PSRAM_CS", "/PSRAM_SCK", "/PSRAM_MOSI", "/PSRAM_MISO",
              "Net-(U3-SIO2)", "Net-(U3-SIO3)")
PSRAM_GPIO = {"CS": 18, "SCK": 19, "MOSI": 20, "MISO": 21}   # project.md
BURST = 16                     # data bytes per CE# cycle: (4 + 16) * 8 / 33 MHz = 4.8 us < tCEM


def hw_spi_role(gpio: int) -> tuple[int, str]:
    """(SPI instance, role) of a GPIO in function 1 (RP2040 DS sec 2.19.2 GPIO function table)."""
    try:
        from sim.chips.rp2040 import spi_role
        return spi_role(gpio)
    except Exception:          # rp2040 model not importable: same table, local copy
        return (gpio // 8) % 2, ("RX", "CSN", "SCK", "TX")[gpio % 4]


def hw_spi_check(wiring: dict[str, int] = PSRAM_GPIO) -> dict:
    """Can RP2040 hardware SPI drive the PSRAM wiring? (No: the roles are shuffled.)"""
    need = {"CS": "CSN", "SCK": "SCK", "MOSI": "TX", "MISO": "RX"}
    rows, inst = {}, set()
    for sig, g in wiring.items():
        i, role = hw_spi_role(g)
        inst.add(i)
        rows[sig] = {"gpio": g, "hw_role": f"SPI{i} {role}", "ok": role == need[sig]}
    ok = all(r["ok"] for r in rows.values()) and len(inst) == 1
    return {"ok": ok, "pins": rows,
            "note": "hardware SPI usable" if ok else "pin roles do not match: PIO SPI needed"}


def pattern(n: int, seed: int = 0xA5) -> bytes:
    return bytes(((k * 37) ^ seed) & 0xFF for k in range(n))


def psram_program(base: int = 0x001000, nbytes: int = 64, f_write: float = 33e6,
                  f_read: float = 33e6, f_fast: float = 50e6, tcem_demo: bool = False,
                  t_wait: float = 200e-6, sio_nodes: tuple[str, str] | None = None):
    """Host firmware for the PSRAM scenario; returns a dict of what it measured."""
    def program(host: SpiHost):
        out = {}
        host.cs_pin.release()                        # PIO pins start as inputs
        yield from host.wait(t_wait)                 # >= tPU 150 us after VDD
        out["ce_idle_V"] = yield from host.probe(host.cs_pin.node)
        if sio_nodes:
            out["sio2_V"] = yield from host.probe(sio_nodes[0])
            out["sio3_V"] = yield from host.probe(sio_nodes[1])
        host.cs_pin.drive(1)
        yield from host.wait(1e-6)

        def cmd(data, freq):
            host.set_freq(freq)
            yield from host.cs(0)
            rx = yield from host.xfer(data)
            yield from host.cs(1)
            yield from host.wait(50e-9)              # tCPH
            return rx

        yield from cmd([CMD["reset_enable"]], f_write)
        yield from cmd([CMD["reset"]], f_write)
        rx = yield from cmd([CMD["read_id"], 0, 0, 0, 0xFF, 0xFF], f_read)
        out["mfid"], out["kgd"] = rx[4], rx[5]
        if (rx[4], rx[5]) != PSRAM["read_id"]:
            raise HostError(f"read ID {rx[4]:02X} {rx[5]:02X}, expected 0D 5D")
        data = pattern(nbytes)
        for off in range(0, nbytes, BURST):
            a = base + off
            yield from cmd([CMD["write"], a >> 16 & 0xFF, a >> 8 & 0xFF, a & 0xFF,
                            *data[off:off + BURST]], f_write)
        got = bytearray()
        for off in range(0, nbytes, BURST):
            a = base + off
            rx = yield from cmd([CMD["read"], a >> 16 & 0xFF, a >> 8 & 0xFF, a & 0xFF,
                                 *([0xFF] * BURST)], f_read)
            got += rx[4:]
        out["read03_ok"] = bytes(got) == data
        fast = bytearray()
        for off in range(0, nbytes, BURST):
            a = base + off
            rx = yield from cmd([CMD["fast_read"], a >> 16 & 0xFF, a >> 8 & 0xFF, a & 0xFF,
                                 0xFF, *([0xFF] * BURST)], f_fast)
            fast += rx[5:]
        out["read0b_ok"] = bytes(fast) == data
        out["readback"] = bytes(got)
        if tcem_demo:                                # 1 MHz, 4 + 16 bytes = 160 us CE# low
            yield from cmd([CMD["read"], 0, 0, 0, *([0xFF] * 16)], 1e6)
        return out
    return program


def run(copper: bool = True, tcem_demo: bool = False, drop_refs=(), nbytes: int = 64,
        verbose: bool = False, board=None) -> dict:
    """Run the PSRAM scenario; returns a result dict (``ok`` plus details)."""
    sim = board_slice(PSRAM_NETS, copper=copper, drop_refs=drop_refs,
                      rail_source=ramp(0.0, 50e-6, 0.0, 3.3), board=board)
    u3 = next((p for p in sim.parts_of("U3") if isinstance(p, Aps6404l)), None)
    if u3 is None:
        raise RuntimeError(f"U3 not mapped to the APS6404L model: {sim.unmapped}")
    sio = (sim.node("U3", "3"), sim.node("U3", "7"))
    host = host_on_gpios(sim, psram_program(nbytes=nbytes, tcem_demo=tcem_demo,
                                            sio_nodes=sio), PSRAM_GPIO)
    t_end = run_until_done(sim.circuit, host, t_max=20e-3, chunk=1e-3)
    m = host.result or {}
    expect_viol = 1 if tcem_demo else 0
    out = {
        "ok": (host.error is None and m.get("read03_ok") and m.get("read0b_ok")
               and len(u3.violations) == expect_viol and m.get("ce_idle_V", 0) > 2.64),
        "error": host.error, "measured": m, "violations": list(u3.violations),
        "sio_state": dict(u3.sio_state), "log": list(u3.log), "resets": u3.resets,
        "hw_spi": hw_spi_check(), "t_end": t_end, "t_done": host.t_done,
        "u3": u3, "host": host, "sim": sim,
        "misreads": host.spi.misreads,
    }
    if verbose:
        print(report(out))
    return out


def report(out: dict) -> str:
    m = out["measured"]
    lines = [f"PSRAM scenario: {'PASS' if out['ok'] else 'FAIL'} "
             f"(sim time {(out['t_done'] or out['t_end']) * 1e6:.1f} us)"]
    if out["error"]:
        lines.append(f"  host error: {out['error']}")
    if "ce_idle_V" in m:
        lines.append(f"  CE# with host released = {m['ce_idle_V']:.3f} V (R22 pull-up)")
    for tag in ("sio2", "sio3"):
        if f"{tag}_V" in m:
            lines.append(f"  {tag.upper()} = {m[f'{tag}_V']:.3f} V")
    if "mfid" in m:
        lines.append(f"  read ID: MF 0x{m['mfid']:02X}, KGD 0x{m['kgd']:02X}; resets {out['resets']}")
    lines.append(f"  write/read 0x03: {m.get('read03_ok')}, fast read 0x0B: {m.get('read0b_ok')}, "
                 f"{len(out['log'])} CE# cycles, MISO misreads {out['misreads']}")
    hw = out["hw_spi"]
    lines.append(f"  hardware SPI on GPIO18-21: {hw['note']}")
    for sig, r in hw["pins"].items():
        lines.append(f"    {sig:4s} GPIO{r['gpio']}: {r['hw_role']:9s} {'ok' if r['ok'] else 'mismatch'}")
    for t, v in out["violations"]:
        lines.append(f"  VIOLATION t={t * 1e6:.2f} us: {v}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tcem", action="store_true", help="add a 160 us CE# burst (tCEM violation)")
    ap.add_argument("--no-sio-pullups", action="store_true", help="fault: remove R15/R16")
    ap.add_argument("--no-copper", action="store_true")
    a = ap.parse_args(argv)
    out = run(copper=not a.no_copper, tcem_demo=a.tcem,
              drop_refs=("R15", "R16") if a.no_sio_pullups else (), verbose=True)
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
