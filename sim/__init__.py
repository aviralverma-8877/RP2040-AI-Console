"""Board simulator for the RP2040 retro console.

The package models the rev 1.1 board in software: a Modified Nodal Analysis
solver for the analog side, behavioral models for the chips, and a Python demo
firmware. See the plan in the project notes for the full layout.

Modules owned so far:
    sim.netlist  - KiCad schematic / netlist import (``load_schematic``,
                   ``load_board``), writes ``sim/data/board.json``.
    sim.params   - datasheet parameters, each with its source.
"""

from pathlib import Path

#: Repository root (the folder that holds ``sim/`` and ``rp2040-retro-console/``).
REPO_ROOT = Path(__file__).resolve().parent.parent
#: KiCad project folder (read-only for the simulator).
KICAD_DIR = REPO_ROOT / "rp2040-retro-console"
#: Master schematic, PCB and KiCad netlist (not the *-for-order* duplicates).
SCH_PATH = KICAD_DIR / "rp2040-retro-console.kicad_sch"
PCB_PATH = KICAD_DIR / "rp2040-retro-console.kicad_pcb"
NET_PATH = KICAD_DIR / "rp2040-retro-console.net"
#: Generated data files.
DATA_DIR = Path(__file__).resolve().parent / "data"
BOARD_JSON = DATA_DIR / "board.json"

__all__ = ["REPO_ROOT", "KICAD_DIR", "SCH_PATH", "PCB_PATH", "NET_PATH",
           "DATA_DIR", "BOARD_JSON"]
