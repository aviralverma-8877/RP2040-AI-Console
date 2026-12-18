import sys, math, heapq
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from brd import *
from shapely.geometry import Point, LineString
from collections import defaultdict
exec(open(__import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), 'conn.py')).read().split('# union find')[0].replace("T = load(sys.argv[1])", "T = load(sys.argv[1])"))

def graph(net):
    G = defaultdict(list)
    def add(a, b, w):
        G[a].append((b, w)); G[b].append((a, w))
    R = lambda p: (round(p[0], 3), round(p[1], 3))
    S = [(R(p1), R(p2), w, L) for p1, p2, w, L, n in SEG if n == net]
    for p1, p2, w, L in S:
        add(p1, p2, math.dist(p1, p2))
    # T junctions
    for p1, p2, w, L in S:
        for q in (p1, p2):
            for a, b, w2, L2 in S:
                if L2 != L or q in (a, b): continue
                ls = LineString([a, b])
                if ls.distance(Point(q)) < (w2/2+w/2):
                    add(q, a, math.dist(q, a)); add(q, b, math.dist(q, b))
    for (p, d, dr, n) in VIA:
        if n == net:
            pr = R(p)
            for p1, p2, w, L in S:
                if LineString([p1,p2]).buffer(w/2).intersects(Point(pr).buffer(d/2)):
                    for q in (p1, p2): add(pr, q, math.dist(q, pr))
    PN = {}
    for P in PADS:
        if P.net != net: continue
        key = ('pad', P.ref, P.num, round(P.x, 2), round(P.y, 2))
        PN.setdefault(P.ref + '.' + P.num, []).append(key)
        g = padgeom(P)
        for (vp, vd, vdr, vn) in VIA:
            if vn == net and g.intersects(Point(vp).buffer(vd/2)): add(key, R(vp), math.dist(vp, (P.x, P.y)))
        for p1, p2, w, L in S:
            if not any(L == l or l == '*.Cu' for l in P.layers): continue
            if LineString([p1,p2]).buffer(w/2).intersects(g):
                for q in (p1, p2): add(key, q, math.dist(q, (P.x, P.y)))
    return G, PN

def dij(G, srcs):
    D = {s: 0 for s in srcs}; h = [(0, i, s) for i, s in enumerate(srcs)]; c = len(h)
    while h:
        d, _, u = heapq.heappop(h)
        if d > D.get(u, 1e9): continue
        for v, w in G[u]:
            if d + w < D.get(v, 1e9):
                D[v] = d + w; c += 1; heapq.heappush(h, (d + w, c, v))
    return D

for net, caps, ics in [('+3V3', None, ['U1', 'U2', 'U3', 'U5', 'U6', 'J3', 'U4']), ('+1V1', None, ['U1'])]:
    G, PN = graph(net)
    capnames = [k for k in PN if k.startswith('C')]
    print('==', net)
    for c in sorted(capnames, key=lambda s: int(s[1:].split('.')[0])):
        D = dij(G, PN[c])
        res = []
        for k, keys in PN.items():
            if k.split('.')[0] in ics:
                dd = min(D.get(x, 1e9) for x in keys)
                res.append((dd, k))
        res.sort()
        cp = [P for P in PADS if P.ref + '.' + P.num == c][0]
        # straight distances
        print(f'  {c} @({cp.x:.2f},{cp.y:.2f}) routed nearest: ' + ', '.join(f'{k}={d:.1f}' for d, k in res[:4]))
    # GND side: straight distance from cap GND pad to nearest GND via / U GND pad
