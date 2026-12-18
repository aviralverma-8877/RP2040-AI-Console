import re, sys
from collections import defaultdict

s = open(sys.argv[1], encoding='utf8').read()
TOK = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')


def parse(t, i=0):
    out = []
    while i < len(t):
        x = t[i]
        if x == '(':
            sub, i = parse(t, i + 1)
            out.append(sub)
        elif x == ')':
            return out, i + 1
        else:
            out.append(x.strip('"'))
            i += 1
    return out, i


tree = parse(TOK.findall(s))[0][0]


def find(n, name):
    return [c for c in n if isinstance(c, list) and c and c[0] == name]


def prop(fp, k):
    for p in find(fp, 'property'):
        if p[1] == k:
            return p[2]
    return ''


nets = defaultdict(list)
with open(sys.argv[2], 'w') as f:
    f.write('== PCB FOOTPRINTS (ref | value | footprint | layer | x,y,rot | MPN) ==\n')
    for fp in find(tree, 'footprint'):
        ref = prop(fp, 'Reference')
        at = find(fp, 'at')[0][1:]
        layer = find(fp, 'layer')[0][1]
        f.write(f"{ref} | {prop(fp,'Value')} | {fp[1]} | {layer} | {','.join(at)} | {prop(fp,'MPN')}\n")
        for pad in find(fp, 'pad'):
            n = find(pad, 'net')
            pf = find(pad, 'pinfunction')
            pt = find(pad, 'pintype')
            name = n[0][-1] if n else '<NO NET>'
            nets[name].append(f"{ref}.{pad[1]}({pf[0][1] if pf else ''}/{pt[0][1] if pt else ''})")
    f.write('\n== PCB NETS from pad assignments (name: ref.pad(pinfunction/pintype)) ==\n')
    for k in sorted(nets):
        f.write(f"{k}: {' '.join(nets[k])}\n")
