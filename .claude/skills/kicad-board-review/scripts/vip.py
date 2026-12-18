import sys
exec(open(__import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), 'conn.py')).read().split('# union find')[0])
from shapely.geometry import Point
for (p,d,dr,n) in VIA:
    vg=Point(p).buffer(d/2); hg=Point(p).buffer(dr/2)
    for P in PADS:
        if P.type!='smd' or 'F.Cu' not in P.layers: continue
        g=padgeom(P)
        if g.intersects(vg):
            print(f'via {p} {n} d{d}: overlaps pad {P.ref}.{P.num} ({P.net}) area={g.intersection(vg).area:.3f} drill_in_pad={g.intersects(hg)} paste={"F.Paste" in P.layers}')
