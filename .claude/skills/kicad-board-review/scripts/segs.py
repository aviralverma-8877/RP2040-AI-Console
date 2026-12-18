import re,sys
s=open(sys.argv[1],encoding='utf8').read()
names=dict(re.findall(r'\(net (\d+) "([^"]*)"\)',s))
out=[]
for m in re.finditer(r'\((segment|arc)\s+\(start ([\d.]+) ([\d.]+)\)\s*(?:\(mid [^)]*\)\s*)?\(end ([\d.]+) ([\d.]+)\)\s*\(width ([\d.]+)\)\s*\(layer "([^"]+)"\)\s*\(net (?:(\d+)|"([^"]*)")',s):
    net=m[9] and names.get(m[9],m[9]) or m[10]
    out.append((net,m[7],float(m[6]),m[2],m[3],m[4],m[5]))
for o in sorted(out): print(*o)
