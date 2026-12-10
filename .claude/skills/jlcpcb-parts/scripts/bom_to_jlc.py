"""Convert a KiCad BOM CSV export into JLCPCB's BOM format, filling LCSC numbers.

usage:
  python -I bom_to_jlc.py KICAD_BOM.csv BOARD.kicad_pcb LCSC_MAP.json OUT.csv [--exclude H1,H2,...]

KICAD_BOM.csv  : KiCad "Generate Bill of Materials" CSV export with grouped
                 Reference/Value/Footprint columns (an LCSC column is optional).
BOARD.kicad_pcb: used to read each footprint's MPN and Manufacturer fields.
LCSC_MAP.json  : {"MPN": "C12345", ...} and optionally {"_notes": {"MPN": "note"}}.
OUT.csv        : written as Comment, Designator, Footprint, LCSC Part #,
                 Quantity, MPN, Manufacturer, Note.  Never overwrite the
                 KiCad export unless you mean to.
"""
import csv, json, re, sys

if len(sys.argv) < 5:
    sys.exit(__doc__)
SRC, PCB, MAP, OUT = sys.argv[1:5]
exclude = set()
if '--exclude' in sys.argv:
    exclude = set(sys.argv[sys.argv.index('--exclude') + 1].split(','))

m = json.load(open(MAP, encoding='utf8'))
notes = m.pop('_notes', {})

pcb = open(PCB, encoding='utf8').read()
info = {}
for block in re.findall(r'\n\t\(footprint "[^"]+"(.*?)\n\t\)', pcb, re.S):
    ref = re.search(r'\(property "Reference" "([^"]+)"', block)[1]
    get = lambda k: (re.search(r'\(property "%s" "([^"]*)"' % k, block) or [None, ''])[1]
    info[ref] = (get('MPN'), get('Manufacturer'))

out = []
for r in csv.DictReader(open(SRC, encoding='utf8')):
    refs = [x.strip() for x in r['Reference'].split(',') if x.strip() and x.strip() not in exclude]
    if not refs:
        continue
    missing = [x for x in refs if x not in info]
    if missing:
        sys.exit(f'BOM references not on the PCB: {missing}')
    mpns = {info[x][0] for x in refs}
    if len(mpns) != 1:
        sys.exit(f'one BOM line has several MPNs: {refs} -> {mpns}')
    mpn = mpns.pop()
    man = {info[x][1] for x in refs}.pop()
    lcsc = (r.get('LCSC') or '').strip() or m.get(mpn, '')
    if r.get('LCSC') and m.get(mpn) and r['LCSC'] != m[mpn]:
        sys.exit(f'LCSC conflict on {refs}: schematic {r["LCSC"]} vs map {m[mpn]}')
    note = notes.get(mpn, '') if lcsc else 'No LCSC part - hand-fit or choose a part'
    out.append({'Comment': r['Value'], 'Designator': ','.join(refs), 'Footprint': r['Footprint'],
                'LCSC Part #': lcsc, 'Quantity': len(refs), 'MPN': mpn, 'Manufacturer': man,
                'Note': note})

with open(OUT, 'w', newline='', encoding='utf8') as f:
    w = csv.DictWriter(f, fieldnames=list(out[0]), quoting=csv.QUOTE_ALL)
    w.writeheader()
    w.writerows(out)
print(f'{OUT}: {len(out)} lines, {sum(o["Quantity"] for o in out)} parts; '
      f'missing LCSC: {[o["Designator"] for o in out if not o["LCSC Part #"]] or "none"}')
