import sys, math
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from brd import *
from shapely.geometry import LineString, Point, Polygon, box
from shapely import affinity
from shapely.strtree import STRtree
from collections import defaultdict

T = load(sys.argv[1])
items = []  # (geom, layer, net, desc)

def padgeom(P):
    if P.shape == 'circle':
        g = Point(P.x, P.y).buffer(P.w / 2, 16)
    elif P.shape == 'oval':
        r = min(P.w, P.h) / 2
        if P.w >= P.h:
            g = LineString([(P.x - P.w / 2 + r, P.y), (P.x + P.w / 2 - r, P.y)]).buffer(r, 16)
        else:
            g = LineString([(P.x, P.y - P.h / 2 + r), (P.x, P.y + P.h / 2 - r)]).buffer(r, 16)
    else:
        g = box(P.x - P.w / 2, P.y - P.h / 2, P.x + P.w / 2, P.y + P.h / 2)
    if P.ang:
        g = affinity.rotate(g, -P.ang, origin=(P.x, P.y))
    return g

PADS = pads(T)
for P in PADS:
    g = padgeom(P)
    lays = []
    for L in P.layers:
        if L in ('*.Cu', 'F&B.Cu'):
            lays += ['F.Cu', 'B.Cu']
        elif L in ('F.Cu', 'B.Cu'):
            lays.append(L)
    for L in lays:
        items.append((g, L, P.net, f'pad {P.ref}.{P.num}', ('pad', P.ref, P.num)))
SEG = []
for s in find(T, 'segment'):
    a = one(s, 'start'); b = one(s, 'end'); w = float(one(s, 'width')[1]); L = one(s, 'layer')[1]; n = one(s, 'net')
    n = n[-1] if n else ''
    p1 = (float(a[1]), float(a[2])); p2 = (float(b[1]), float(b[2]))
    g = LineString([p1, p2]).buffer(w / 2, 8) if p1 != p2 else Point(p1).buffer(w / 2)
    items.append((g, L, n, f'seg {p1}-{p2} w{w}', ('seg', p1, p2)))
    SEG.append((p1, p2, w, L, n))
VIA = []
for v in find(T, 'via'):
    a = one(v, 'at'); d = float(one(v, 'size')[1]); n = one(v, 'net'); n = n[-1] if n else ''
    p = (float(a[1]), float(a[2]))
    g = Point(p).buffer(d / 2, 16)
    for L in ('F.Cu', 'B.Cu'):
        items.append((g, L, n, f'via {p}', ('via', p)))
    VIA.append((p, d, float(one(v, 'drill')[1]), n))
ZONE = []
for zi, z in enumerate(find(T, 'zone')):
    n = one(z, 'net'); n = n[-1] if n else ''
    for k, fpol in enumerate(find(z, 'filled_polygon')):
        L = one(fpol, 'layer')[1]
        pts = [(float(p[1]), float(p[2])) for p in one(fpol, 'pts')[1:] if p[0] == 'xy']
        g = Polygon(pts).buffer(0)
        items.append((g, L, n, f'zone{zi}.{k} {L} area={g.area:.1f}', ('zone', zi, k)))
        ZONE.append((zi, k, L, n, g))

# union find
par = list(range(len(items)))
def f(i):
    while par[i] != i:
        par[i] = par[par[i]]; i = par[i]
    return i
geoms = [it[0] for it in items]
tree = STRtree(geoms)
shorts = []
for i, it in enumerate(items):
    for j in tree.query(it[0]):
        j = int(j)
        if j <= i: continue
        jt = items[j]
        if jt[1] != it[1]: continue
        if not it[0].intersects(jt[0]): continue
        if it[2] == jt[2]:
            par[f(i)] = f(j)
        else:
            if it[2] and jt[2]:
                ov = it[0].intersection(jt[0]).area
                if ov > 1e-4:
                    shorts.append((it[3], it[2], jt[3], jt[2], ov))
# TH pads/vias connect layers: same desc pads on F and B
bykey = defaultdict(list)
for i, it in enumerate(items):
    if it[4][0] in ('pad', 'via'):
        bykey[it[4]].append(i)
for k, l in bykey.items():
    for i in l[1:]:
        par[f(i)] = f(l[0])

print('SHORTS (different-net copper overlapping):')
for s in shorts: print('  ', s)
# per-net pad clusters
netpads = defaultdict(list)
for i, it in enumerate(items):
    if it[4][0] == 'pad' and it[2] and not it[2].startswith('unconnected'):
        netpads[it[2]].append(i)
print('\nNETS with pads not all connected:')
for n, l in sorted(netpads.items()):
    groups = defaultdict(set)
    for i in l:
        groups[f(i)].add(items[i][3])
    if len(groups) > 1:
        print(f'  {n}: {len(groups)} islands')
        for g in groups.values():
            print('      ', sorted(g))
# dangling vias / zone islands
print('\nZone fill pieces:')
for zi, k, L, n, g in ZONE:
    print('  ', zi, k, L, n, f'area={g.area:.1f}', 'bounds', [round(x, 1) for x in g.bounds])
import pickle
