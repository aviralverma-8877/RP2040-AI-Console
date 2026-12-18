import sys, math
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from brd import *
from collections import defaultdict
T = load(sys.argv[1])
refs = sys.argv[2].split(',')
for fp in find(T, 'footprint'):
    ref = prop(fp, 'Reference')
    if ref not in refs and refs != ['ALL']: continue
    at = one(fp, 'at'); fx, fy = float(at[1]), float(at[2]); fa = float(at[3]) if len(at) > 3 else 0
    ext = defaultdict(lambda: [1e9, 1e9, -1e9, -1e9])
    texts = []
    for g in fp:
        if not isinstance(g, list) or not g[0].startswith('fp_'): continue
        L = one(g, 'layer')
        if not L: continue
        L = L[1]
        pts = []
        for k in ('start', 'end', 'mid', 'center'):
            e = one(g, k)
            if e: pts.append((float(e[1]), float(e[2])))
        pp = one(g, 'pts')
        if pp: pts += [(float(p[1]), float(p[2])) for p in pp[1:] if p[0] == 'xy']
        if g[0] == 'fp_text':
            texts.append((L, g[1:3]))
        if g[0] == 'fp_circle':
            c = one(g, 'center'); e = one(g, 'end'); r = math.dist((float(c[1]), float(c[2])), (float(e[1]), float(e[2])))
            pts += [(float(c[1]) + r, float(c[2]) + r), (float(c[1]) - r, float(c[2]) - r)]
        for x, y in pts:
            dx, dy = rot(x, y, fa); X, Y = fx + dx, fy + dy
            E = ext[L]; E[0] = min(E[0], X); E[1] = min(E[1], Y); E[2] = max(E[2], X); E[3] = max(E[3], Y)
    print(ref, prop(fp, 'Value'), fp[1], (fx, fy, fa))
    for L, E in sorted(ext.items()):
        print(f'   {L:10s} x {E[0]:.2f}..{E[2]:.2f}  y {E[1]:.2f}..{E[3]:.2f}')
    for t in texts:
        if t[0] in ('Dwgs.User', 'Cmts.User'): print('   text', t)
