"""Compare schematic nets (from sch_nets.py) with PCB pad nets (from pcbparse.py).

usage: python parity.py sch_nets.txt pcb_connectivity.txt

Nets are compared as sets of ref.pin, ignoring net names (so auto-named nets
match) and single-pin unconnected nets.
"""
import sys


def load(path):
    nets = []
    for line in open(path, encoding='utf8'):
        if ': ' not in line or line.startswith('=='):
            continue
        name, rest = line.rstrip().split(': ', 1)
        if name == '<NO NET>':
            continue
        nets.append(frozenset(x.split('(')[0] for x in rest.split()))
    return nets


sch = load(sys.argv[1])
pcb = load(sys.argv[2])
S = {n for n in sch if len(n) > 1}
P = {n for n in pcb if len(n) > 1}
sch_pins = {p for n in sch for p in n}
pcb_pins = {p for n in pcb for p in n if '.' in p and not p.endswith('.')}

print(f'multi-pin nets: schematic {len(S)}, pcb {len(P)}')
print('nets only in schematic:', [sorted(n) for n in S - P] or 'none')
print('nets only in pcb:', [sorted(n) for n in P - S] or 'none')
print('pins only in schematic:', sorted(sch_pins - pcb_pins) or 'none')
print('pins only in pcb:', sorted(pcb_pins - sch_pins) or 'none')
print('PARITY OK' if S == P and sch_pins == pcb_pins else 'PARITY MISMATCH')
