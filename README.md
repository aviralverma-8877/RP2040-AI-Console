# RP2040 Retro Console

An open-hardware retro game console built around the Raspberry Pi **RP2040**
microcontroller. This repository contains the complete KiCad design (schematic,
PCB layout, symbol/footprint libraries) and the manufacturing outputs (Gerbers,
drill files, BOM and placement data) needed to have the board built and
assembled at JLCPCB.

![3D render of the assembled PCB](rp2040-retro-console-manufacturing/rp2040-retro-console-3d.png)

> **Status: rev 1.0, not yet ready to order.** A design review found issues
> that must be fixed in KiCad first. The full fix list is in
> [`rev1.1-vector-fix-prompt.txt`](rev1.1-vector-fix-prompt.txt):
> - the FE1.1s hub must use its Rev B power configuration;
> - the USB-C footprint slots don't meet JLCPCB's limits;
> - the original 3.3 V LDO is out of stock.

## Features

- **MCU:** RP2040 (dual-core Arm Cortex-M0+), 12 MHz crystal
- **Flash:** 16 MB QSPI flash (Winbond W25Q128JV)
- **PSRAM:** 8 MB APMemory APS6404L, single-bit SPI on GPIO18–21 driven by PIO
  (the Murmulator 1 wiring)
- **Video and audio:** HDMI connector, with TMDS driven directly from the
  RP2040 in the PicoDVI style. Audio is carried over HDMI.
- **Storage:** microSD card slot (SPI0) for games
- **Controllers:** two USB-A host ports (P1 / P2) behind an **FE1.1s** USB 2.0
  hub. An FSUSB42 mux connects the RP2040's USB either to the USB-C port
  (BOOTSEL / flashing) or to the hub.
- **Power:** USB-C input (5 V, **1.5 A or more recommended**), CC resistors,
  polyfuse protection, and a 3.3 V SOT-223 LDO (MIC5209-3.3; the original
  AP7361C-33E is out of stock)
- **Debug / programming:** SWD header, plus RESET and BOOTSEL buttons

## What it can play

The pinout matches the **Murmulator 1** reference board for HDMI, SD and PSRAM,
so existing RP2040 emulators run with minimal changes:

| System | Firmware | Notes |
|---|---|---|
| NES | [pico-infonesPlus](https://github.com/PicoPlus-devel/pico-infonesPlus) (`HW_CONFIG 12`) | Full speed, HDMI audio |
| Master System / Game Gear / SG-1000 | pico-smsplus | Most games full speed, HDMI audio |
| ZX Spectrum 48K/128K | [fruit-bat/pico-zxspectrum](https://github.com/fruit-bat/pico-zxspectrum) (Murmulator HDMI-audio build) | USB keyboard and joysticks |
| Game Boy (DMG) | pico-peanutGB | Close to its limit; some flicker |

**Firmware note:** each build must drive **GPIO22 high** before starting USB
host mode. This switches the FSUSB42 mux from USB-C to the hub, so the
gamepads become reachable.

SNES, Game Boy Color, PC Engine and the 8-bit home computers need an RP2350
and are out of scope. Networking is planned for rev 2.

## Repository layout

```
rp2040-retro-console/                    KiCad 10 project
├─ rp2040-retro-console.kicad_pro        Main project file
├─ rp2040-retro-console.kicad_sch        Schematic
├─ rp2040-retro-console.kicad_pcb        PCB layout (master)
├─ rp2040-retro-console-parts.kicad_sym  Project symbols (FE1.1s, FSUSB42)
├─ rp2040-retro-console.pretty/          Project footprints
├─ *-for-order.*                         Duplicate board variant (to be removed in rev 1.1)
├─ rp2040-retro-console.csv              Raw KiCad BOM export (stale; use the JLC BOM)
├─ rp2040-retro-console.net              Netlist
├─ vector-drafts/                        Earlier schematic drafts and SVG exports
└─ *.png                                 Layout detail renders

rp2040-retro-console-manufacturing/      Fab and assembly outputs
├─ gerbers/                              Gerber and drill files
├─ rp2040-retro-console-gerbers.zip      Zipped Gerbers for upload
├─ rp2040-retro-console-bom-jlc.csv      JLCPCB BOM (with LCSC part numbers)
├─ rp2040-retro-console-cpl-jlc.csv      JLCPCB CPL (with rotation/offset corrections)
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
   - `rp2040-retro-console-manufacturing/rp2040-retro-console-gerbers.zip`
   - BOM: `rp2040-retro-console-manufacturing/rp2040-retro-console-bom-jlc.csv`
   - CPL: `rp2040-retro-console-manufacturing/rp2040-retro-console-cpl-jlc.csv`

   Order options:
   - 2 layers, 1.6 mm, **ENIG** finish.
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
python -I .claude/skills/jlcpcb-parts/scripts/bom_from_pcb.py rp2040-retro-console/rp2040-retro-console.kicad_pcb rp2040-retro-console-manufacturing/rp2040-retro-console-bom-jlc.csv --notes .claude/skills/jlcpcb-parts/lcsc_map.json
python -I .claude/skills/jlcpcb-parts/scripts/pos_to_jlc.py rp2040-retro-console/rp2040-retro-console.kicad_pcb rp2040-retro-console-manufacturing/rp2040-retro-console-cpl-jlc.csv --fix .claude/skills/jlcpcb-parts/cpl_fixes.json
```

## Design review tooling

`.claude/` holds [Claude Code](https://claude.com/claude-code) review agents
and skills:
- **`kicad-board-review`** runs a full schematic, layout, gerber and BOM review.
- **`jlcpcb-parts`** handles LCSC lookups and the BOM/CPL conversion.

The scripts parse the KiCad files directly, so KiCad doesn't need to be
installed.

## License

No license has been specified yet. Until one is added, all rights are reserved
by the author. If you'd like this to be reusable open hardware, consider adding
a license such as [CERN-OHL](https://ohwr.org/project/cernohl) for the hardware
and MIT/Apache-2.0 for any firmware.
