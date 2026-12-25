# RP2040 Retro Console

An open-hardware retro game console built around the Raspberry Pi **RP2040**
microcontroller. This repository contains the complete KiCad design — schematic,
PCB layout, symbol/footprint libraries — along with the manufacturing outputs
(Gerbers, drill files, and fabrication/assembly data) needed to have the board
built.

![3D render of the assembled PCB](docs/rp2040-retro-console-3d.png)

## Features

- **MCU:** RP2040 (dual-core Arm Cortex-M0+) with a 12 MHz crystal
- **Flash:** 16 MB QSPI flash (Winbond W25Q128JV)
- **PSRAM:** 8 MB QSPI PSRAM (Lyontek LY68L6400) for extra working memory
- **Video out:** HDMI connector (DVI/HDMI signalling driven from the RP2040 PIO)
- **Storage:** SHOU HAN TF PUSH push-push microSD socket (J3) for games and assets
- **Controllers:** two USB-A host ports behind an **FE1.1s** USB 2.0 hub, with an
  FSUSB42 USB mux
- **Expansion:** 2x10 GPIO header (J10) with all 13 free GPIOs, 3.3 V and ground
- **Power:** USB-C input with CC resistors, polyfuse protection, and an
  AP7361C 3.3 V LDO regulator
- **Debug / programming:** SWD header plus RESET and BOOTSEL buttons
- **Hand-solder friendly:** every resistor, capacitor, fuse and the power LED is
  size 1206, and the board prints part values instead of reference codes

The board is 78 x 58 mm, 2 layers, 1.6 mm thick.

## GPIO header (J10)

Seen from the component side, with the header along the bottom edge:

| Row | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
|---|---|---|---|---|---|---|---|---|---|---|
| Top | GND | 1 | 15 | 17 | GND | 24 | GND | 27 | 29 | GND |
| Bottom | 3V3 | 0 | 14 | 16 | 3V3 | 23 | 25 | 26 | 28 | 3V3 |

Numbers are RP2040 GPIO numbers. GPIO26 to GPIO29 can also be analog inputs.

- **3.3 V logic only.** 5 V on any GPIO can damage the RP2040.
- Keep everything powered from the 3V3 pins to about **100 mA** in total. The
  same regulator feeds the rest of the board.

The other GPIOs are in use: 2 to 5 microSD, 6 to 13 HDMI, 18 to 21 PSRAM and 22
USB mux select (low = USB-C, high = USB-A hub). Firmware must drive GPIO22 high
before it starts USB host mode, or the gamepad ports are not connected.

## Repository layout

```
rp2040-retro-console.kicad_pro        Project file: open this in KiCad
rp2040-retro-console.kicad_sch        Schematic
rp2040-retro-console.kicad_pcb        PCB layout
rp2040-retro-console.net              Netlist
rp2040-retro-console.pretty/          Custom footprints
rp2040-retro-console-parts.kicad_sym  Custom symbols
3dmodels/                             STEP models missing from KiCad's library

output/                               Files for ordering, also in each release
├─ rp2040-retro-console-gerbers.zip   Gerber and drill files
├─ rp2040-retro-console-bom.csv       Bill of materials (BOM)
└─ rp2040-retro-console-cpl.csv       Component positions (CPL) in mm

docs/                                 Pictures, DRC and ERC reports, stencil file
```

## Building the hardware

1. Open `rp2040-retro-console.kicad_pro` in
   [KiCad](https://www.kicad.org/) (checked with version 10.0.9).
2. Review the schematic and PCB, and re-run DRC/ERC if you make changes.
3. To fabricate, upload `output/rp2040-retro-console-gerbers.zip`
   to your PCB manufacturer, and use `output/rp2040-retro-console-bom.csv` as the BOM.
   The same files are attached to the
   [latest release](https://github.com/aviralverma-8877/RP2040-AI-Console/releases/latest).
   Order 2 layers, 1.6 mm, 1 oz copper. The design meets
   [LionCircuits' published limits](https://www.lioncircuits.com/pcb-manufacturing-capabilities)
   (MII service) and its file names follow their convention.
4. Build and test one board before making more.

### Hand soldering

The 1206 parts use KiCad's hand-solder footprints with longer pads. The RP2040
(U1) has a ground pad underneath and needs hot air or a hot plate. The USB-C and
HDMI connectors, FE1.1s hub (U5) and FSUSB42 mux (U6) have fine-pitch pins.

Some values had no clear space on the board, so they are not printed. Check
these in KiCad:

| Part | Value | Part | Value |
|---|---|---|---|
| C6, C18, C28, C32 | 100nF | R28 | 2.7k 1% |
| C14 | 1uF | U3 | LY68L6400 (PSRAM) |
| R18, R19, R29 | 10k | U6 | FSUSB42 (USB mux) |

The power LED (D1) is marked PWR.

### Fitting the microSD socket

Use the **SHOU HAN TF PUSH** (LCSC [C393941](https://www.lcsc.com/product-detail/C393941.html))
for J3. Its footprint is `rp2040-retro-console:microSD_SHOUHAN_TF-PUSH`; other
sockets, including the earlier Molex 104031-0811, do not fit it. See the
[datasheet](https://datasheet.lcsc.com/datasheet/pdf/dc83ceb7bc09989eab2815b685da60e4.pdf?productCode=C393941).
It is a push-push socket: push the card in to latch it, push again to eject.

Viewed from the component side with the USB-A ports on the right, slide the
card in from the **left edge** toward the RP2040. The row of eight terminals
is at the back of the socket, facing the board interior, with pin 1 (DAT2)
nearest HDMI and pin 8 (DAT1) nearest the upper left mounting hole. The socket
front is flush with the board edge, and a latched card sticks out a little
past it so it can be pushed to eject. Keep the enclosure opening clear for that
stroke.

![Top view of J3 with the card outline extending left of the vertical PCB edge and solder mask openings in purple](docs/J3-orientation.png)

For hand assembly, seat the two locating posts in their holes, tack opposite
shell tabs and recheck alignment before soldering the remaining joints. Pad 9
is the unused card-detect contact. The schematic symbol's second detect pin
(pin 10) has no pad on this socket, so a schematic-parity check reports it;
that warning is expected. All four shell tabs connect to ground.

For factory assembly, the [CPL file](output/rp2040-retro-console-cpl.csv)
is for JLCPCB. Coordinates are in mm, and the rotations of J2, J7, J10 and U2–U6
and the positions of J1, J2, J8 and J9 are corrected for JLCPCB's part library, so they
differ from a CPL exported directly from KiCad. J3 is on top at 270°. Check the
placement preview before paying, and recheck the values for any other assembler.

## Design checks

The [DRC report](docs/design-rules-check.json)
has no unconnected nets and no errors. It lists six `lib_footprint_mismatch`
warnings for J1, J2, J3, J8, J9 and U6, whose footprints differ slightly from the
library copies, the expected J3 pin 10 parity note described above, and a missing
description field on J10. The [ERC report](docs/electrical-rules-check.json)
has no violations.

The Gerber files were also read back and their copper rebuilt: all 100 nets are
joined, with no shorts or breaks.

FE1.1s pin 20 (VDD5) is left unconnected, as its datasheet requires when the hub
runs from an external 3.3 V supply.

These checks are software only. HDMI and USB signal quality, PSRAM at full speed,
temperatures and firmware still need testing on a built board.

The microSD lines (SCK, MOSI, MISO, CS) were simulated in ngspice on the earlier
0603 layout. The present tracks are 9 to 24% shorter, and the simulation has not
been repeated. Each line was modelled as the driver, then the routed trace as a transmission line, then the
receiver. The model used worst-case RP2040 drive (170 Ω at 4 mA, 57 Ω at 12 mA),
a 10 pF card input and the 10k pull-ups. Each line carries about 19 pF, half the
SD limit of 40 pF. No line rings: overshoot stays below 0.25 V.

| Setting | Clock rise time | 25 MHz | 50 MHz (high speed) |
|---|---|---|---|
| RP2040 default 4 mA drive | about 7 ns | pass | fail: the limit is 3 ns |
| RP2040 12 mA drive, fast slew | about 2.2 ns | pass | pass |

SPI-mode SD at 25 MHz works with the default pin settings. To run the card at
50 MHz, set the SD pins to 12 mA drive and fast slew in firmware with
`gpio_set_drive_strength(pin, GPIO_DRIVE_STRENGTH_12MA)` and
`gpio_set_slew_rate(pin, GPIO_SLEW_RATE_FAST)`.

## Bill of materials

The full BOM lives in
[`output/rp2040-retro-console-bom.csv`](output/rp2040-retro-console-bom.csv).
It uses JLCPCB's column headings. Each line gives the value, references,
footprint, JLCPCB/LCSC part number, quantity, manufacturer and MPN. The part
data comes from the symbol fields in the schematic, which also hold datasheet
links. Mounting holes H1–H4 are excluded because they are not purchased parts.

These parts were chosen because JLCPCB was short of the earlier ones:

- **J1:** HRO TYPE-C-31-M-12 (LCSC C165948), the part the footprint is drawn for.
- **U3:** Lyontek LY68L6400SLIT (LCSC C261881). It has the same pinout, size, SOP-8
  package and 2.7–3.6 V supply as the AP Memory APS6404L-3SQR-SN, which also fits.
  Do not fit a 1.8 V PSRAM.
- **F1:** Littelfuse 1206L150THWR (LCSC C118413), 1.5 A hold, 8 V. It is the
  1206L150THYR on a different reel.

Stock changes daily, so check it before ordering.

## 3D models

KiCad's 3D library has no model for J1, J3, SW1 or SW2, so the board uses
these stand-ins:

- **J1 (USB-C):** KiCad's GCT USB4105 16-pin top-mount model. Its outline,
  pegs and shell legs match the HRO TYPE-C-31-M-12 footprint.
- **J3 (microSD):** KiCad's Hirose DM3AT push-push model, shifted so its front
  lines up with the TF PUSH. It is about 1 mm narrower than the real socket and
  its contacts sit about 1.3 mm off the TF PUSH pads, so use it for looks only.
- **SW1, SW2:** simplified STEP models in
  [`3dmodels/`](3dmodels/).

That folder also keeps simplified block models of J1 and J3 as a fallback.
`make_models.py` rebuilds them from the footprint outlines; run
`python3 make_models.py` in that folder. No extra packages are needed.

## License

No license has been specified yet. Until one is added, all rights are reserved
by the author. If you'd like this to be reusable open hardware, consider adding
a license such as [CERN-OHL](https://ohwr.org/project/cernohl) for the hardware
and MIT/Apache-2.0 for any firmware.
