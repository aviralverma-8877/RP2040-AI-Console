"""Look up LCSC / JLCPCB part numbers for manufacturer part numbers (MPNs).

usage:
  python -I lcsc_lookup.py MPN [MPN ...]
  python -I lcsc_lookup.py --bom bom.csv [--col MPN]      # read MPNs from a CSV column
  options: --json results.json   (write full results)

Queries JLCPCB's public parts search (same C-numbers as LCSC). Prints exact
model matches first, with package, stock and library type (base = JLC "basic",
expand = "extended"). Listings named "JLCPCB Assembly" with 0 stock are
placeholders; prefer the manufacturer listing with stock.
"""
import csv, json, sys, time, urllib.request

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
URL = "https://jlcpcb.com/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList"

args = sys.argv[1:]
out_json = None
mpns = []
i = 0
col = 'MPN'
bom = None
while i < len(args):
    a = args[i]
    if a == '--json':
        out_json = args[i + 1]; i += 2
    elif a == '--bom':
        bom = args[i + 1]; i += 2
    elif a == '--col':
        col = args[i + 1]; i += 2
    else:
        mpns.append(a); i += 1
if bom:
    for row in csv.DictReader(open(bom, encoding='utf8')):
        if row.get(col) and row[col] not in mpns:
            mpns.append(row[col])
if not mpns:
    sys.exit(__doc__)


def query(kw):
    body = json.dumps({"keyword": kw, "currentPage": 1, "pageSize": 25}).encode()
    req = urllib.request.Request(URL, data=body, headers={
        "Content-Type": "application/json", "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r).get('data') or {}
    return data.get('componentPageInfo', {}).get('list') or []


def norm(s):
    return ''.join(ch for ch in (s or '').upper() if ch.isalnum())


results = {}
for m in mpns:
    try:
        rows = [dict(code=c.get('componentCode'), model=c.get('componentModelEn'),
                     pkg=c.get('componentSpecificationEn'), stock=c.get('stockCount'),
                     lib=c.get('componentLibraryType'), brand=c.get('componentBrandEn'),
                     desc=c.get('erpComponentName')) for c in query(m)]
    except Exception as e:
        print(f'{m}: ERROR {e}')
        continue
    exact = [r for r in rows if norm(r['model']) == norm(m)]
    exact.sort(key=lambda r: -(r['stock'] or 0))
    results[m] = dict(exact=exact, top=rows[:8])
    if exact:
        for r in exact[:3]:
            print(f"{m:24} {r['code']:11} {r['pkg'] or '':18} stock={r['stock']:<9} lib={r['lib']:6} {r['brand']} | {r['desc']}")
    else:
        print(f"{m:24} NO EXACT MATCH; closest: " + '; '.join(
            f"{r['code']} {r['model']} ({r['pkg']}, stock {r['stock']})" for r in rows[:5]))
    time.sleep(0.5)

if out_json:
    json.dump(results, open(out_json, 'w', encoding='utf8'), indent=1, ensure_ascii=False)
    print('wrote', out_json)
