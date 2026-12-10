"""Build a JLCPCB-format BOM directly from the PCB's footprint fields.

usage: python -I bom_from_pcb.py BOARD.kicad_pcb OUT.csv [--notes lcsc_map.json]

Uses each footprint's Value, MPN, Manufacturer and LCSC properties (set them
with kicad-board-review/scripts/set_fields.py). Footprints with
exclude_from_bom are skipped. Lines are grouped by Value + footprint + MPN + LCSC.
Fails if a part has no LCSC number, so gaps can't slip into an order.
"""
import csv, json, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pcb_parts import footprints

if len(sys.argv) < 3:
    sys.exit(__doc__)
pcb, out = sys.argv[1], sys.argv[2]
notes = {}
if '--notes' in sys.argv:
    notes = json.load(open(sys.argv[sys.argv.index('--notes') + 1], encoding='utf8')).get('_notes', {})

key = lambda r: [int(t) if t.isdigit() else t for t in re.split(r'(\d+)', r)]
groups = {}
for f in footprints(pcb):
    if not f['in_bom']:
        continue
    k = (f['value'], f['footprint'], f['mpn'], f['lcsc'], f['manufacturer'])
    groups.setdefault(k, []).append(f['ref'])

rows = []
for (val, fp, mpn, lcsc, man), refs in groups.items():
    refs.sort(key=key)
    rows.append({'Comment': val, 'Designator': ','.join(refs), 'Footprint': fp, 'LCSC Part #': lcsc,
                 'Quantity': len(refs), 'MPN': mpn, 'Manufacturer': man, 'Note': notes.get(mpn, '')})
rows.sort(key=lambda r: key(r['Designator'].split(',')[0]))
missing = [r['Designator'] for r in rows if not r['LCSC Part #']]
with open(out, 'w', newline='', encoding='utf8') as fh:
    w = csv.DictWriter(fh, fieldnames=list(rows[0]), quoting=csv.QUOTE_ALL)
    w.writeheader()
    w.writerows(rows)
print(f'{out}: {len(rows)} lines, {sum(r["Quantity"] for r in rows)} parts; missing LCSC: {missing or "none"}')
if missing:
    sys.exit(1)
