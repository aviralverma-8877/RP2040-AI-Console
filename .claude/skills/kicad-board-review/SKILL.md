---
name: kicad-board-review
description: Deep multi-agent review of the RP2040 retro console KiCad design (schematic, PCB layout, gerbers/drill, BOM and CPL) against the product goals and JLCPCB fab + assembly. Use when asked to review, re-check, or sign off the board before ordering, or after the user says they corrected something.
---

# KiCad board review (RP2040 retro console)

Read `reference/project.md` first — it holds the product goals, file list,
architecture and history. KiCad / kicad-cli may not be installed; every check
here works on the raw s-expression and Gerber/Excellon files with Python.

## 1. Find what changed
- List the project files with timestamps and md5. Compare against the last review.
- Check whether the schematic, PCB, gerbers, drill, BOM and CPL are from the same
  revision. Gerbers/drill must be newer than the last PCB save, and the PCB md5
  must be unchanged since they were plotted.
- Note any KiCad lock files (`~*.lck`): KiCad is open and files may still change.

## 2. Build connectivity (scratch dir outside the project, e.g. `$TEMP/board-review`)
Scripts are in `scripts/`. Run them from the repo root; the KiCad files are in `rp2040-retro-console/`.
Set `PYTHONDONTWRITEBYTECODE=1`, so no `__pycache__` lands in the repo.

| Script | Purpose |
|---|---|
| `pcbparse.py BOARD.kicad_pcb out.txt` | Footprints (ref/value/footprint/pos/MPN) and every net's pads |
| `sch_nets.py SCH.kicad_sch out.txt` | Schematic nets rebuilt from wires/labels/pins (also prints NC flags, single labels) |
| `parity.py sch.txt pcb.txt` | Schematic vs PCB parity as pin sets (KiCad can't, the projects are split) |
| `conn.py BOARD` | Copper connectivity incl. zone fills: shorts and partially-routed nets |
| `clr.py BOARD` | Different-net copper clearance (<0.2 mm), hole-to-hole (<0.305 mm), via-edge, power track widths. Uses true roundrect corners |
| `vip.py BOARD` | Vias overlapping SMD pads (`drill_in_pad=True` = open via-in-pad) |
| `holes.py BOARD` | Hole-to-hole and hole-to-other-net copper |
| `decap.py BOARD` | Routed distance from each decoupling cap to the IC power pins |
| `path.py BOARD NET SRC` | Routed distance along one net from a pad |
| `segs.py BOARD` | All track segments (net, layer, width, endpoints) |
| `nets.py BOARD [filter]` / `fpext.py BOARD REF,REF` | Per-net routing summary / footprint pad dump |
| `set_fields.py FIELDS.json SCH PCB...` | Set Value/MPN/Manufacturer/LCSC and BOM/pos exclusions as safe text edits. Preserves CRLF and touches no copper or wiring. Verify parity afterwards |

These need `shapely` for the geometry scripts. Lessons learned:
- Model roundrect pads with their real corner radius. A rect model produced 41
  false clearance violations on 45° tracks near pad corners.
- NPTH pads have no copper, so gerber copper flash counts = copper pads + vias − NPTH.
- KiCad writes slots in Excellon route mode (`G00…M15 G01…M16`), not always G85.
- Footprint pads and board vias are different things: the 9 U1 EP vias are board
  vias (intentional GND/thermal), not part of the QFN footprint.

## 3. Dispatch the reviewers in parallel
Project subagents are in `.claude/agents/`. Send them in one message, each with
what changed since the last review:
- `console-goals-reviewer`: can the hardware meet the goals (NES/SNES, HDMI audio, 2 USB pads, power)
- `power-usb-reviewer`: USB-C power, LDO, FE1.1s hub, FSUSB42 mux, USB-A ports, ESD
- `rp2040-core-reviewer`: RP2040, flash, PSRAM, SD, HDMI/TMDS, audio path, decoupling
- `pcb-layout-reviewer`: routing, SI, power, mechanical, gerber/drill vs board, JLCPCB rules
- `bom-assembly-reviewer`: sch↔PCB↔BOM↔CPL consistency, LCSC parts, rotations, JLC PCBA

For a small change, re-check it inline instead of dispatching all five.

## 4. Verify, then report
- Re-verify any CRITICAL claim yourself (datasheet text, a script run, the drill file)
  before reporting it. Agents can be confidently wrong.
- Report a single prioritised list: blocking for fab / blocking for assembly /
  risks / verified OK, with file:line or coordinates, plus a clear go/no-go.
- For datasheets: if WebSearch/WebFetch fail, `curl` direct PDF/GitHub raw URLs into
  the scratch dir. For JLC/LCSC parts, use the `jlcpcb-parts` skill.
