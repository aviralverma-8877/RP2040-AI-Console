---
name: jlcpcb-parts
description: Find LCSC/JLCPCB part numbers and stock for MPNs, keep the board's MPN/LCSC fields up to date, and generate JLCPCB BOM and CPL files for PCB assembly orders. Use when the user asks for LCSC numbers, JLC BOM/CPL files, stock checks, or JLCPCB assembly prep.
---

# JLCPCB parts, BOM and CPL

All commands run from the repo root with `python -I`. Set `PYTHONDONTWRITEBYTECODE=1` first.
- The board is `rp2040-retro-console/rp2040-retro-console.kicad_pcb`.
- Outputs go to `rp2040-retro-console-manufacturing/`.

## 1. Look up LCSC numbers and stock
```
python -I .claude/skills/jlcpcb-parts/scripts/lcsc_lookup.py CL10B104KB8NNNC RP2040
python -I .claude/skills/jlcpcb-parts/scripts/lcsc_lookup.py --bom rp2040-retro-console-manufacturing/rp2040-retro-console-bom-jlc.csv --json $TEMP/lcsc.json
```
- The script uses JLCPCB's public parts search: POST `https://jlcpcb.com/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList`
  with `{"keyword": MPN, "currentPage": 1, "pageSize": 25}`. Its C-numbers are the same as LCSC's.
  `lcsc.com` search pages and `wmsc.lcsc.com` return Access Denied from scripts.
- `lib=base` means a JLC **basic** part (no setup fee). `expand` means **extended** (a setup fee per part).
- Ignore "JLCPCB Assembly" listings with 0 stock, and descriptions marked 【邮寄专用】 (mail-only).
  Match the **full order code**. For example, the plain "FE1.1s" listing (C2832700) had 0 stock,
  while FE1.1s-BSOP28BCNTR (C42383361) was in stock.
- Check that the package matches the footprint. Record substitutes in `lcsc_map.json` `_notes`.
- Stock changes daily. AP7361C-33E-13 went from 40 to oversold within a day, so re-check before ordering.

## 2. Keep the part fields on the board
These files drive the fields:
- `lcsc_map.json`: MPN → LCSC map.
- `board_fields.json`: per-ref overrides (Value, MPN, Manufacturer, Datasheet) and BOM/position exclusions.

Apply them to the schematic and PCB:
```
python -I .claude/skills/kicad-board-review/scripts/set_fields.py .claude/skills/jlcpcb-parts/board_fields.json rp2040-retro-console/rp2040-retro-console.kicad_sch rp2040-retro-console/rp2040-retro-console.kicad_pcb
```
Close KiCad first. Afterwards, check schematic/PCB parity and `git diff --stat`; you should see only property insertions.

## 3. Generate the JLC BOM and CPL straight from the PCB
```
python -I .claude/skills/jlcpcb-parts/scripts/bom_from_pcb.py rp2040-retro-console/rp2040-retro-console.kicad_pcb rp2040-retro-console-manufacturing/rp2040-retro-console-bom-jlc.csv --notes .claude/skills/jlcpcb-parts/lcsc_map.json
python -I .claude/skills/jlcpcb-parts/scripts/pos_to_jlc.py rp2040-retro-console/rp2040-retro-console.kicad_pcb rp2040-retro-console-manufacturing/rp2040-retro-console-cpl-jlc.csv --fix .claude/skills/jlcpcb-parts/cpl_fixes.json
```
- **BOM:** groups parts by Value, footprint, MPN and LCSC; skips `exclude_from_bom`; and fails if any part lacks an LCSC number.
- **CPL:** writes `Designator, Mid X, Mid Y, Layer, Rotation`, with an mm suffix, Y negative as in KiCad's position export, and rotation 0–360. It skips `exclude_from_pos_files`.
- **`cpl_fixes.json` corrections:**
  - Each entry adds a rotation and an offset where JLC's footprint orientation or origin differs from KiCad's.
  - Entries are only valid for the footprint and rotation they were measured at. Re-derive them when a part changes.
  - Measure them by comparing the part's EasyEDA/JLC footprint pads with the KiCad pads.
- A KiCad `.pos` CSV also works as input to `pos_to_jlc.py`. `bom_to_jlc.py` converts a KiCad BOM export instead.

## 4. Before ordering assembly
- BOM designators = CPL designators = PCB parts, minus the mounting holes.
- Every line has stock ≥ board quantity plus attrition.
- Through-hole parts (J7, J8, J9) are set for through-hole soldering, or marked do-not-place.
- In JLC's placement preview, pin 1 and polarity are right for every IC, LED and connector.
  J3 (microSD, C5912397) has no JLC footprint, so ask JLC to confirm it.
