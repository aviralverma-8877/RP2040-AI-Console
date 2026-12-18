import sys, math
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from brd import *
from collections import defaultdict, Counter
T = load(sys.argv[1])
segs = defaultdict(list); vias = defaultdict(list)
for s in find(T, 'segment'):
    a = one(s, 'start'); b = one(s, 'end'); w = float(one(s, 'width')[1]); L = one(s, 'layer')[1]; n = one(s, 'net'); n = n[-1] if n else ''
    segs[n].append(((float(a[1]), float(a[2])), (float(b[1]), float(b[2])), w, L))
for v in find(T, 'via'):
    a = one(v, 'at'); n = one(v, 'net'); n = n[-1] if n else ''
    vias[n].append((float(a[1]), float(a[2])))
PADS = pads(T)
pn = defaultdict(list)
for P in PADS: pn[P.net].append(f'{P.ref}.{P.num}@({P.x:.2f},{P.y:.2f})')
for n in sorted(set(segs) | set(vias)):
    S = segs[n]
    lens = defaultdict(float); ws = Counter()
    for p1, p2, w, L in S:
        d = math.dist(p1, p2); lens[L] += d; ws[(w, L)] += round(d, 2)
    print(f'{n}: len ' + ', '.join(f'{L}={v:.2f}' for L, v in lens.items()) + f' total={sum(lens.values()):.2f} vias={len(vias[n])} widths={dict(ws)}')
    if len(sys.argv) > 2 and any(k in n for k in sys.argv[2].split(',')):
        print('    pads:', pn[n])
        for p1, p2, w, L in S: print('     ', L, w, p1, p2, f'{math.dist(p1,p2):.3f}')
        print('     vias', vias[n])
