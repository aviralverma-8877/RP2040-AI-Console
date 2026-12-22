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
- **Storage:** Molex 104031-0811 push-pull microSD socket (J3) for games and assets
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
├─ rp2040-retro-console-3d.png        3D preview (some models missing)
├─ rp2040-retro-console-placement.csv Component positions in mm
├─ J3-orientation.png                 Top view of the socket and card
├─ design-rules-check.json            DRC report
└─ electrical-rules-check.json        ERC report
```

## Building the hardware

1. Open `rp2040-retro-console/rp2040-retro-console.kicad_pro` in
   [KiCad](https://www.kicad.org/) (checked with version 10.0.9).
2. Review the schematic and PCB, and re-run DRC/ERC if you make changes.
3. To fabricate, upload `rp2040-retro-console-manufacturing/rp2040-retro-console-gerbers.zip`
   to your PCB manufacturer, and use `rp2040-retro-console.csv` as the BOM.

### Fitting the microSD socket

Use **Molex 104031-0811** for J3. The old Würth socket and the uxcell socket
are not approved substitutes for this footprint. See the [Molex drawing](https://www.molex.com/content/dam/molex/molex-dot-com/products/automated/en-us/salesdrawingpdf/104/104031/1040310811_sd.pdf).

Viewed from the component side with the USB-A ports on the right, slide the
card in from the **left edge** toward the RP2040. The row of eight terminals
faces the left edge, with pin 1 (DAT2) nearest HDMI and pin 8 (DAT1) nearest
the upper left mounting hole. The seated card extends about 2.9 mm past the
board. Leave room to grip it and pull it out.

![Top view of J3 with the card outline extending left of the vertical PCB edge and solder mask openings in purple](rp2040-retro-console-manufacturing/J3-orientation.png)

For hand assembly, align the terminals, tack opposite shell tabs and recheck
alignment before soldering the remaining joints. Pads 9 and 10 are unused
card-detect contacts. All four shell tabs connect to ground. The 3D preview
omits J3 because its STEP model was unavailable.

For factory assembly, the [placement CSV](rp2040-retro-console-manufacturing/rp2040-retro-console-placement.csv)
uses KiCad coordinates in mm and lists J3 on top at +90°. Check the assembler's
preview against the terminal row above because library rotation conventions vary.

## Bill of materials

The full BOM lives in
[`rp2040-retro-console/rp2040-retro-console.csv`](rp2040-retro-console/rp2040-retro-console.csv),
including LCSC part numbers and datasheet links for the key ICs.

## License

No license has been specified yet. Until one is added, all rights are reserved
by the author. If you'd like this to be reusable open hardware, consider adding
a license such as [CERN-OHL](https://ohwr.org/project/cernohl) for the hardware
and MIT/Apache-2.0 for any firmware.
