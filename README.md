# RP2040 Retro Console

An open-hardware retro game console built around the Raspberry Pi **RP2040**
microcontroller. This repository contains the complete KiCad design — schematic,
PCB layout, symbol/footprint libraries — along with the manufacturing outputs
(Gerbers, drill files, and fabrication/assembly data) needed to have the board
built.

![3D render of the assembled PCB](rp2040-retro-console-manufacturing/rp2040-retro-console-3d.png)

## Features

- **MCU:** RP2040 (dual-core Arm Cortex-M0+) with a 12 MHz crystal
- **Flash:** 16 MB QSPI flash (Winbond W25Q128JV)
- **PSRAM:** 8 MB QSPI PSRAM (APMemory APS6404L) for extra working memory
- **Video out:** HDMI connector (DVI/HDMI signalling driven from the RP2040 PIO)
- **Storage:** microSD card slot for games and assets
- **Controllers:** two USB-A host ports (P1 / P2) behind an **FE1.1s** USB 2.0
  hub, with an FSUSB42 USB mux
- **Power:** USB-C input with CC resistors, polyfuse protection, and an
  AP7361C 3.3 V LDO regulator
- **Debug / programming:** SWD header plus RESET and BOOTSEL buttons

## Repository layout

```
rp2040-retro-console/                 KiCad project (schematic, PCB, libraries)
├─ rp2040-retro-console.kicad_pro     Project file
├─ rp2040-retro-console.kicad_sch     Schematic
├─ rp2040-retro-console.kicad_pcb     PCB layout
├─ rp2040-retro-console.csv           Bill of materials (BOM)
├─ rp2040-retro-console.net           Netlist
├─ *-for-order.*                      Variant prepared for fabrication
├─ rp2040-retro-console.pretty/       Custom footprint library
├─ vector-drafts/                     Earlier schematic drafts & SVG exports
└─ *.png                              Layout detail renders

rp2040-retro-console-manufacturing/   Fab & assembly outputs
├─ gerbers/                           Gerber + drill files
├─ rp2040-retro-console-gerbers.zip   Zipped Gerbers for upload to a fab
├─ rp2040-retro-console-3d.png        3D render
├─ design-rules-check.json            DRC report
└─ electrical-rules-check.json        ERC report
```

## Building the hardware

1. Open `rp2040-retro-console/rp2040-retro-console.kicad_pro` in
   [KiCad](https://www.kicad.org/) (version 7 or newer).
2. Review the schematic and PCB, and re-run DRC/ERC if you make changes.
3. To fabricate, upload `rp2040-retro-console-manufacturing/rp2040-retro-console-gerbers.zip`
   to your PCB manufacturer, and use `rp2040-retro-console.csv` as the BOM.

## Bill of materials

The full BOM lives in
[`rp2040-retro-console/rp2040-retro-console.csv`](rp2040-retro-console/rp2040-retro-console.csv),
including LCSC part numbers and datasheet links for the key ICs.

## License

No license has been specified yet. Until one is added, all rights are reserved
by the author. If you'd like this to be reusable open hardware, consider adding
a license such as [CERN-OHL](https://ohwr.org/project/cernohl) for the hardware
and MIT/Apache-2.0 for any firmware.
