# RP2040 retro console board simulator (`sim/`)

A Python model of the rev 1.1 board. Each component stamps its I-V equation
into a Modified Nodal Analysis solver (`sim/solver.py`). Nets are built from the
PCB copper (`R = rho*L/(w*t)`, 35 um copper, vias) so each pad sees its own IR
drop. The chips (RP2040, W25Q128, APS6404L, FE1.1s, FSUSB42, MCP1826S, SD card)
are behavioral models: they read pin voltages through a logic bridge with
thresholds and drive Thevenin outputs. The demo firmware is Python written
against a Pico-SDK-like API.

The simulator only reads the KiCad files in `rp2040-retro-console/`; it never
writes to them. `sim/data/board.json` and `sim/data/pcb_nets.json` are generated
from those files.

## Running

Use Python 3.12 (`py -3.12`; numpy, matplotlib, pytest). Run all commands from the
repo root.

```sh
py -3.12 -m sim all              # every scenario; writes sim/out/
py -3.12 -m sim boot usb_mux     # selected scenarios
py -3.12 -m sim all --fast       # SD: no FAT walk; SD/PSRAM: ideal nets
py -3.12 -m sim list             # names + one-line descriptions
py -3.12 -m pytest sim/tests -q  # unit, scenario and fault-injection tests
```

`sim all` prints a pass/fail table and returns exit code 1 when any scenario
fails. On the current schematic it is *expected* to fail, because the failing
checks are real board findings (see the report). It writes these files to
`sim/out/`:

- `report.md`: the summary table; every check with its value and limit; key
  numbers; what each scenario did not model; and the full-board model mapping,
  including every unmapped part and the reason.
- `summary.csv`, `checks.csv`, `budget_loads.csv`, `hdmi_levels_lanes.csv` and
  `usb_mux_steps.csv`.
- Waveforms, each as `.csv` and `.png`:
  - `power_up_rails`: VBUS, +5V, +3V3 at U4 and at U1, J8/J9 VBUS and RUN.
  - `power_up_current`: the current drawn from the source.
  - `boot_qspi`: the bootrom reading the flash.
  - `demo_sd_cmd17`: the demo's SD block read.
  - `demo_psram`: the demo's PSRAM read ID.

A full run takes about 2 minutes. BLAS is pinned to one thread
(`OPENBLAS_NUM_THREADS=1`, set by `sim/__main__.py` and
`sim/tests/conftest.py`). Without this, the many small dense solves run about
20x slower.

Regenerate the data after a KiCad change:
`py -3.12 -m sim.netlist` (board.json), then `py -3.12 -m sim.pcb` (pcb_nets.json).

## Scenarios

| name | what it checks |
|---|---|
| `power_up` | Transient. A USB-C source sees the 5.1k Rd and turns VBUS on, then F1 -> +5V -> MCP1826S soft start -> +3V3. Checks: inrush peak and charge (against the USB 2.0 10 uF rule); +3V3 rise, overshoot and monotonic ramp; RUN release with no glitch; +3V3 droop at the RP2040 pads on a boot -> full load step; J8 droop when J9 is plugged in; no PTC trip; LDO never in current limit; the output-cap stability rule. Chips are RailLoad sinks. |
| `budget` | DC with PTC self-heating, at 25 and 40 C. Checks: total current against a 1.5 A charger and a 500 mA PC port; F1/F2/F3 hold margins; J8/J9 VBUS at 500 mA against 4.75 V; U4 dissipation, Tj and headroom at 4.75 / 5.5 V; copper IR drop on every power net. |
| `boot` | RP2040 + W25Q128 models on the schematic nets. Normal boot: QSPI_SS high, JEDEC ID EF 40 18, app starts. BOOTSEL held: QSPI_SS low through R27, USB boot, D+ pull-up. Then the **demo firmware** boots from flash and runs GPIO22 high, SD init with a CMD17 read of the iNES header, the PSRAM ID and write/read-back over PIO SPI, and a TMDS toggle. The SD card and APS6404L models sit on the real nets with their pull-ups. |
| `usb_mux` | FSUSB42 + FE1.1s models on the full board (USB nets from copper). At reset SEL is low and the PC sees the RP2040. With GPIO22 high the RP2040 sees the hub and PAD1/PAD2 enumerate, with their VBUS at or above 4.75 V. With GPIO22 low the route goes back. Also checks the CC window, the mux Ron, the FE1.1s straps and the Rev B power pins. |
| `sd_read` | A stand-in SPI0 host on U1 GPIO2-5 and the SD card model in J3 (copper on). Runs CMD0/8/ACMD41/58, walks FAT16 to `/NES/TEST.NES` and reads the ROM header. Checks CRC, the timing rules (74 clocks, 400 kHz init), the pull-ups and MISO idle. |
| `psram` | A stand-in PIO SPI host on GPIO18-21 and the APS6404L model. Runs reset, read ID 0D/5D, write, 0x03 read-back and 0x0B fast read. Checks the CE# idle level from R22, SIO2/SIO3 held high, and tCEM / clock / power-up timing. It also notes that hardware SPI cannot drive these pins (INFO). |
| `hdmi_levels` | DC solve of GPIO6-13 through the 270R resistors into a 50 ohm / 3.3 V sink at 12 mA drive. Checks the single-ended swing, the PicoDVI window, common mode, per-pin and total IOVSS current, the solver against the hand formula, and intra- and inter-pair skew from the PCB lengths. |
| `crystals` | Y1: CL_eff against 10 pF, pulling, negative-resistance margin, drive level. Y2: ppm budget against USB HS +/-500 ppm. |
| `static_rules` | Netlist rules: power pins, floating CMOS inputs, NC pins, the firmware GPIO map (Murmulator 1 / HW_CONFIG 12) and the required pull-ups and pull-downs. |

Status: PASS; WARN (passes, but rests on an estimate or has no margin); FAIL;
INFO (a fact, not judged); ERROR (the scenario raised an exception). An ERROR is
reported with its traceback and is never skipped.

### Fault injection

`sim/tests/test_faults.py` edits an in-memory copy of `board.json` and checks
that the matching check flips from PASS to FAIL:

| fault | check that flips |
|---|---|
| SD SCK/MOSI swapped (U1 pins 4/5) | `sd_read` header and transactions; `static_rules` gpio_map |
| R30 removed | `static_rules` /USB_SEL pull-down |
| R30 removed and pad pulls disabled | `usb_mux` SEL defaults low |
| U3 CE# open | `psram` read ID and read-back |
| C16/C17 changed to 33 pF | `crystals` Y1 CL_eff (19.5 pF) |
| both gamepads at 500 mA | `usb_mux` PAD1/PAD2 VBUS at or above 4.75 V |

Every runner in `sim/__main__.py` takes `board=` (a `sim.netlist.Board`), so you
can run any scenario on a modified copy:

```python
import copy
from sim.netlist import load_board
from sim.__main__ import run_scenario
b = copy.deepcopy(load_board())
b.components["C16"].value = "33pF"
print(run_scenario("crystals", board=b).status)
```

## What the simulator cannot check

- **Signal integrity at speed.** TMDS (252 Mb/s) and USB are solved as DC
  levels and slow edges. There is no transmission-line model, impedance, eye,
  crosstalk, return-path or EMI analysis. Skew is computed from PCB track
  lengths only.
- **Real USB electrical and protocol behaviour.** Attach is detected from the
  D+/D- pull-up voltages and enumeration is logical. There is no chirp, reset
  timing, packets, high-speed signalling or hub transaction translation.
- **Real firmware binaries.** The demo is Python against a Pico-SDK-like API,
  not the compiled infonesPlus/Murmulator UF2. The bootrom, PIO programs, DVI
  encoder and XIP cache are behavioral stand-ins, and the bootrom timings are
  estimates.
- **Assembly and manufacturing.** It does not check footprints, polarity,
  rotation, solder joints, paste, BOM/CPL or JLC part availability. Use the
  `kicad-board-review` and `jlcpcb-parts` skills for those.
- **The GND plane.** The GND pour is a fixed 1 mOhm. Cuts or islands in the
  pour are not detected.
- **Thermal behaviour beyond the lumped models.** U4 uses theta_JA and each
  PTC is a single thermal mass. There is no board-level heat spreading.
- **Oscillator start-up.** Crystal margin and pulling come from formulas with
  an estimated gm and Cm.
- **Parameter accuracy.** Values tagged `[verify]` or `[est]` in
  `sim/params.py` (and the `FE_EXTRA` / `XTAL_EST` tables) were not checked
  against the datasheet PDFs. A pass or fail that depends on them is only as
  good as those numbers.
- **Coverage of each scenario.** Each scenario builds only the part of the
  board it needs. The others are stubs (ideal rails, RailLoad sinks, stand-in
  SPI hosts). The report lists these under "Not simulated by a real model".

## Adding a part

1. Write the model in `sim/chips/<part>.py` (or `sim/parts/` for a generic
   part). Subclass `sim.parts.Part`, declare `nodes` (plus `branches` /
   `internal` if needed) and implement `stamp(ctx)`. Chips with logic should use
   the `sim.parts.digital.Pin` bridge and the `sample` / `update` hooks.
   `sim/INTERFACES.md` sections 2-5 document the contract.
2. Put the datasheet numbers in `sim/params.py`. Cite the table and tag each
   value [DS], [verify] or [est].
3. Register a factory so `build_board()` maps the schematic part to the model:

   ```python
   from sim.registry import register

   @register(name="mypart", mpn="MPN-PREFIX", priority=10)
   def make_mypart(b):                      # b: sim.registry.Binding
       return MyPart(b.ref, {n: b.node_named(n) for n in ("VCC", "IN", "OUT", "GND")})
   ```

   `load_plugins()` imports every module in `sim.chips`, so nothing else needs
   wiring. An import error appears as `PLUGIN ERROR` in the mapping report, and
   a factory that raises appears as unmapped with its reason.
4. Add tests in `sim/tests/` and, if the part needs its own scenario, a module
   in `sim/scenarios/` plus a runner in `sim/__main__.py` (`SCENARIOS`). The
   runner should take `board=` and return a `sim.report.ScenarioResult`.
