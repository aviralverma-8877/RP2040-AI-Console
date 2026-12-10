"""Convert a KiCad component-placement CSV into JLCPCB CPL format.

usage:
  python -I pos_to_jlc.py KICAD-all-pos.csv|BOARD.kicad_pcb OUT-cpl.csv [--fix FIXES.json] [--rot REF=DEG,...]

Given a .kicad_pcb, positions are read straight from the board (same values
KiCad's position export writes; footprints marked exclude_from_pos_files are skipped).

Input columns : Ref, Val, Package, PosX, PosY, Rot, Side   (KiCad .pos CSV)
Output columns: Designator, Mid X, Mid Y, Layer, Rotation  (JLCPCB CPL)

Corrections for parts whose JLC library footprint has a different zero
orientation or origin than the KiCad footprint:
  --fix FIXES.json  {"REF": {"rot": +deg, "dx": mm, "dy": mm, "why": "..."}, ...}
                    dx/dy are added in the CPL frame (same sign as the file's
                    Mid X / Mid Y; KiCad's CSV Y is already negative).
                    Offsets are only valid for the footprint *and rotation* they
                    were measured at - re-derive them if a part is rotated.
  --rot REF=DEG     quick extra rotation adds, applied on top of --fix.
Always confirm in JLC's placement preview.
"""
import csv, json, sys

if len(sys.argv) < 3:
    sys.exit(__doc__)
src, dst = sys.argv[1], sys.argv[2]
fix = {}
if '--fix' in sys.argv:
    fix = {k: v for k, v in json.load(open(sys.argv[sys.argv.index('--fix') + 1], encoding='utf8')).items()
           if not k.startswith('_')}
if '--rot' in sys.argv:
    for kv in sys.argv[sys.argv.index('--rot') + 1].split(','):
        k, v = kv.split('=')
        fix.setdefault(k, {})
        fix[k]['rot'] = fix[k].get('rot', 0) + float(v)

if src.endswith('.kicad_pcb'):
    # read positions straight from the board, in KiCad's .pos CSV conventions
    import os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from pcb_parts import footprints
    rows = [{'Ref': f['ref'], 'PosX': f['x'], 'PosY': -f['y'], 'Rot': f['rot'], 'Side': f['side']}
            for f in footprints(src) if f['in_pos']]
else:
    rows = list(csv.DictReader(open(src, encoding='utf8')))
refs = {p['Ref'] for p in rows}
unknown = sorted(set(fix) - refs)
if unknown:
    sys.exit(f'fixes reference parts not in the placement file: {unknown}')
with open(dst, 'w', newline='', encoding='utf8') as f:
    w = csv.writer(f, quoting=csv.QUOTE_ALL)
    w.writerow(['Designator', 'Mid X', 'Mid Y', 'Layer', 'Rotation'])
    for p in rows:
        c = fix.get(p['Ref'], {})
        x = float(p['PosX']) + c.get('dx', 0)
        y = float(p['PosY']) + c.get('dy', 0)
        rot = (float(p['Rot']) + c.get('rot', 0)) % 360
        w.writerow([p['Ref'], f'{x:.4f}mm', f'{y:.4f}mm',
                    'Top' if p['Side'].lower() == 'top' else 'Bottom', f'{rot:g}'])
print(f'{dst}: {len(rows)} rows; corrections applied to {sorted(fix) or "none"}')
