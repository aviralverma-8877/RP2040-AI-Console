import sys, math
exec(open(__import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), 'conn.py')).read().split('# union find')[0])
from shapely.strtree import STRtree

# rebuild pad geometry with true roundrect corners
def rr_geom(P):
    g = padgeom(P)
    if P.shape == 'roundrect':
        r = one(P.raw, 'roundrect_rratio')
        rad = float(r[1]) * min(P.w, P.h) if r else 0
        if rad > 0:
            g = box(P.x - P.w / 2 + rad, P.y - P.h / 2 + rad, P.x + P.w / 2 - rad, P.y + P.h / 2 - rad).buffer(rad, 16)
            if P.ang:
                g = affinity.rotate(g, -P.ang, origin=(P.x, P.y))
    return g
PG = {(P.ref, P.num, P.x, P.y): rr_geom(P) for P in PADS}
items = [((PG.get((it[4][1], it[4][2], P.x, P.y)) if False else it[0]), *it[1:]) for it in items]
new = []
pi = iter(PADS)
for it in items:
    new.append(it)
items = []
padlist = list(PADS)
k = 0
for it in new:
    if it[4][0] == 'pad':
        # pads were appended in PADS order, once per copper layer
        P = next(p for p in padlist if p.ref == it[4][1] and p.num == it[4][2])
        cand = [p for p in padlist if p.ref == it[4][1] and p.num == it[4][2]]
        # choose pad whose square geometry matches this item
        P = min(cand, key=lambda p: padgeom(p).symmetric_difference(it[0]).area)
        items.append((rr_geom(P), *it[1:]))
    else:
        items.append(it)

# copper clearance between different nets (tracks/vias/pads; zones excluded since fill obeys its own clearance)
CU = [it for it in items if it[4][0] != 'zone']
geoms = [it[0] for it in CU]
tree = STRtree(geoms)
MIN = 0.2 - 0.005
bad = {}
for i, it in enumerate(CU):
    for j in tree.query(it[0].buffer(MIN)):
        j = int(j)
        if j <= i: continue
        jt = CU[j]
        if jt[1] != it[1] or jt[2] == it[2]: continue
        if it[4][0] == 'pad' and jt[4][0] == 'pad' and it[4][1] == jt[4][1]: continue  # same footprint pad-pad (fp design)
        d = it[0].distance(jt[0])
        if d < MIN:
            k = tuple(sorted((it[3], jt[3])))
            bad[k] = min(d, bad.get(k, 9))
print(f'copper clearance < 0.2 mm (different nets): {len(bad)}')
for (a, b), d in sorted(bad.items(), key=lambda x: x[1])[:40]:
    print(f'  {d:.3f}  {a}  <->  {b}')

# hole-to-hole (vias vs vias and vias vs PTH pads)
# P.drill is the raw token list after 'drill': ['0.4'] or ['oval', '0.8', '1.7'].
# Model every hole (round or slot) as a shapely shape so slots are measured correctly.
from shapely.geometry import Point as _Pt, LineString as _Ls
from shapely import affinity as _aff


def hole_geom(P):
    d = [x for x in P.drill if not isinstance(x, list)]
    if d and d[0] == 'oval':
        dx, dy = float(d[1]), float(d[2] if len(d) > 2 else d[1])
        r = min(dx, dy) / 2
        if dx >= dy:
            g = _Ls([(P.x - dx / 2 + r, P.y), (P.x + dx / 2 - r, P.y)]).buffer(r, 16)
        else:
            g = _Ls([(P.x, P.y - dy / 2 + r), (P.x, P.y + dy / 2 - r)]).buffer(r, 16)
        if P.ang:
            g = _aff.rotate(g, -P.ang, origin=(P.x, P.y))
        return g
    return _Pt(P.x, P.y).buffer(float(d[0]) / 2, 16)


holes = [(_Pt(p).buffer(dr / 2, 16), f'via {p}') for p, d, dr, n in VIA]
for P in PADS:
    if getattr(P, 'drill', None):
        holes.append((hole_geom(P), f'pad {P.ref}.{P.num}'))
hh = []
for i in range(len(holes)):
    for j in range(i + 1, len(holes)):
        (g1, a), (g2, b) = holes[i], holes[j]
        if a.startswith('pad') and b.startswith('pad') and a.split('.')[0] == b.split('.')[0]:
            continue  # holes within one footprint are the footprint's own design
        g = g1.distance(g2)
        if g < 0.305:
            hh.append((g, a, b))
print(f'hole-to-hole < 0.305 mm: {len(hh)}')
for g, a, b in sorted(hh)[:20]:
    print(f'  {g:.3f}  {a}  <->  {b}')

# via ring distance to board edge
xs = [p[0] for p, *_ in VIA]; ys = [p[1] for p, *_ in VIA]
edge = [(p, min(p[0] - 100, 178 - p[0], p[1] - 100, 158 - p[1]) - d / 2) for p, d, dr, n in VIA]
print('closest via copper to board edge:', min(edge, key=lambda e: e[1]))

# track widths on power nets
from collections import Counter
c = Counter((n, w) for p1, p2, w, L, n in SEG if n in ('+5V', '+3V3', '/VBUS1', '/VBUS2', 'Net-(F1-Pad1)', '+1V1', '/VD18', 'GND'))
print('power track widths:', sorted(c.items()))
