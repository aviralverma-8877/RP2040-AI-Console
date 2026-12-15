# RP2040 Retro Console

An open-hardware retro game console built around the Raspberry Pi **RP2040**
microcontroller. This repository contains the complete KiCad design (schematic,
PCB layout, symbol/footprint libraries) and the manufacturing outputs (Gerbers,
drill files, BOM and placement data) needed to have the board built and
assembled at JLCPCB.

![3D render of the assembled PCB](rp2040-retro-console-manufacturing/rp2040-retro-console-3d.png)

> **Status: rev 1.0 + order fixes (2026-12-10), orderable as a prototype.**
> ERC 0 errors and DRC 0 errors / 0 unconnected / parity OK (KiCad 10.0.8, JLCPCB
> rules). Fixed since rev 1.0: the USB-C shell slots now meet JLCPCB limits, and
> U4 is now an MCP1826S-3.3, which is stable with ceramic capacitors. The
> MIC5209 needs ~1 Ω ESR output caps, and the original AP7361C is out of stock.
> Known open items (layout work in
> [`rev1.1-vector-fix-prompt.txt`](rev1.1-vector-fix-prompt.txt)):
> - no USB/HDMI ESD protection, and little bulk capacitance on the USB-A ports;
> - decoupling and crystal placement;
> - no audio DAC.

## Features

- **MCU:** RP2040 (dual-core Arm Cortex-M0+), 12 MHz crystal
- **Flash:** 16 MB QSPI flash (Winbond W25Q128JV)
- **PSRAM:** 8 MB APMemory APS6404L, single-bit SPI on GPIO18–21 driven by PIO
  (the Murmulator 1 wiring)
- **Video and audio:** HDMI connector, with TMDS driven directly from the
  RP2040 in the PicoDVI style. Audio is carried over HDMI by the Frens and
  ZX builds; the xrip ports need an I2S DAC (rev 1.1 item B1).
- **Storage:** microSD card slot (SPI0) for games
- **Controllers:** two USB-A host ports (P1 / P2) behind an **FE1.1s** USB 2.0
  hub. Players are assigned in connection order, not by port. An FSUSB42 mux connects the RP2040's USB either to the USB-C port
  (BOOTSEL / flashing) or to the hub.
- **Power:** USB-C input, CC resistors, polyfuse protection, and a 3.3 V 1 A
  SOT-223 LDO (MCP1826S-3302E/DB). Use a USB-C charger that advertises
  **1.5 A or more**: the board has only 5.1 k Rd and can't detect the source's
  capability. A PC USB 2.0 port guarantees only 500 mA, which is enough only
  with low-power pads.
- **Debug / programming:** SWD header, plus RESET and BOOTSEL buttons

## What it can play

The pinout matches the **Murmulator 1** reference board for HDMI, SD and PSRAM,
so existing RP2040 emulators run after a source rebuild with a small USB-mux
patch (see the firmware note):

| System | Firmware | Notes |
|---|---|---|
| NES | [pico-infonesPlus](https://github.com/PicoPlus-devel/pico-infonesPlus) (`HW_CONFIG 12`) | Full speed, HDMI audio |
| Master System / Game Gear / SG-1000 | pico-smsplus | HDMI audio. On RP2040 some games (e.g. Afterburner) are slow or don't run, and some show red flashing |
| ZX Spectrum 48K/128K | [fruit-bat/pico-zxspectrum](https://github.com/fruit-bat/pico-zxspectrum) (Murmulator HDMI-audio build, PicoDVI `audio` branch) | USB keyboard and joysticks. Remove `EAR_PIN=22` from `murmulator_common_defines` (it fights the mux pull-down) |
| Game Boy (DMG) | pico-peanutGB | Close to its limit; some flicker. No Murmulator M1 RP2040 binary is published (only pico2): build with `bld.sh -c 12`. Never flash the PimoroniDVI build: its SD CS is GPIO22 |

**Firmware note:** no released UF2 does this, so every firmware has to be
rebuilt from source:
- Drive **GPIO22 high** before starting USB host mode. This switches the
  FSUSB42 mux from USB-C to the hub, so the gamepads become reachable.
- Frens USB-drive mode must drive GPIO22 low before device `tusb_init` and
  high again when it ends.
- Build for 16 MB flash. Use the `pico` board, not `pico_w`.

Prebuilt UF2s still run, but they can't see the USB pads.

SNES, Game Boy Color, PC Engine and the C64/CPC/BBC need an RP2350
and are out of scope. Networking is planned for rev 2.

## Repository layout

```
rp2040-retro-console/                    KiCad 10 project
├─ rp2040-retro-console.kicad_pro        Main project file
├─ rp2040-retro-console.kicad_sch        Schematic
├─ rp2040-retro-console.kicad_pcb        PCB layout (master)
├─ rp2040-retro-console-parts.kicad_sym  Project symbols (FE1.1s, FSUSB42)
├─ rp2040-retro-console.pretty/          Project footprints
├─ 3dmodels/                             STEP models not in the KiCad library (J1, J3, SW1/SW2)
├─ *-for-order.*                         Duplicate board variant (to be removed in rev 1.1)
├─ rp2040-retro-console.csv              Raw KiCad BOM export (stale; use the JLC BOM)
├─ rp2040-retro-console.net              Netlist
├─ vector-drafts/                        Earlier schematic drafts and SVG exports
└─ *.png                                 Layout detail renders

output/                                  Files to upload to JLCPCB, plus PDFs
├─ rp2040-retro-console-gerbers.zip      Gerbers + drill (upload as the PCB)
├─ rp2040-retro-console-bom-jlc.csv      JLCPCB BOM (with LCSC part numbers)
├─ rp2040-retro-console-cpl-jlc.csv      JLCPCB CPL / pick-and-place (with rotation/offset corrections)
├─ rp2040-retro-console-schematic.pdf    Schematic
└─ rp2040-retro-console-board-layout.pdf Board layout: F.Cu, B.Cu, F.Silkscreen, assembly (F.Fab)

rp2040-retro-console-manufacturing/      Fab and assembly outputs
├─ gerbers/                              Gerber and drill files
├─ rp2040-retro-console.step             Full board STEP model (for enclosure design)
├─ rp2040-retro-console-3d.png           3D render
├─ design-rules-check.json               DRC report
└─ electrical-rules-check.json           ERC report

.claude/                                 Claude Code review agents and skills
rev1.1-vector-fix-prompt.txt             Rev 1.1 fix list (KiCad / Vector)
```

## Building the hardware

1. Open `rp2040-retro-console/rp2040-retro-console.kicad_pro` in
   [KiCad](https://www.kicad.org/) **10 or newer**. The files use the KiCad 10
   format and won't open in KiCad 7–9.
2. Re-run ERC and DRC after any change.
3. To order from JLCPCB with assembly, upload:
   - `output/rp2040-retro-console-gerbers.zip`
   - BOM: `output/rp2040-retro-console-bom-jlc.csv`
   - CPL: `output/rp2040-retro-console-cpl-jlc.csv`

   Order options:
   - 2 layers, 1.6 mm, **ENIG** finish.
   - Recommended: **via-in-pad epoxy fill & capped**. U1's exposed pad has 9
     open 0.4 mm GND vias under its paste windows, which risks solder wicking.
   - Economic PCBA, top side only.
   - Edge rails on the **top and bottom** edges only (J2, J8 and J9 overhang
     the left and right edges).
   - Through-hole soldering for J7, J8 and J9.

   Check rotations in JLC's placement preview before paying. J3 (microSD) has
   no JLC library footprint, so ask JLC to confirm its orientation.

### Regenerating the BOM and CPL

The JLC files are generated from the PCB's MPN, Manufacturer and LCSC fields.
Run these from the repository root:

```
python -I .claude/skills/jlcpcb-parts/scripts/bom_from_pcb.py rp2040-retro-console/rp2040-retro-console.kicad_pcb output/rp2040-retro-console-bom-jlc.csv --notes .claude/skills/jlcpcb-parts/lcsc_map.json
python -I .claude/skills/jlcpcb-parts/scripts/pos_to_jlc.py rp2040-retro-console/rp2040-retro-console.kicad_pcb output/rp2040-retro-console-cpl-jlc.csv --fix .claude/skills/jlcpcb-parts/cpl_fixes.json
```

## Design review tooling

`.claude/` holds [Claude Code](https://claude.com/claude-code) review agents
and skills:
- **`kicad-board-review`** runs a full schematic, layout, gerber and BOM review.
- **`jlcpcb-parts`** handles LCSC lookups and the BOM/CPL conversion.

The scripts parse the KiCad files directly, so KiCad doesn't need to be
installed. ERC/DRC and the Gerber/drill plots were run with a portable,
unpacked copy of KiCad 10.0.8 (`kicad-cli`).

## 3D models (for enclosure design)

Every placed part has a 3D model, so `File → Export → STEP` in KiCad gives a
complete board model. The parts missing from the KiCad 10 library are in
`rp2040-retro-console/3dmodels/`:
- **J1 USB-C (HRO TYPE-C-31-M-12)** and **SW1/SW2 (USAKRO UK-B0240G25-SP25Y):**
  the manufacturer models from LCSC/EasyEDA (C165948, C493277), aligned to the
  footprints.
- **J3 microSD (Würth 693072010801):** a dimensioned **body (envelope) model**,
  13.6 × 13.7 mm and 1.85 mm high, from the footprint's fab outline. The height
  is an assumption, so check it against the Würth drawing before designing the
  card slot opening.
- The mounting holes H1–H4 have no model; they are drilled in the board.

## License

No license has been specified yet. Until one is added, all rights are reserved
by the author. If you'd like this to be reusable open hardware, consider adding
a license such as [CERN-OHL](https://ohwr.org/project/cernohl) for the hardware
and MIT/Apache-2.0 for any firmware.
