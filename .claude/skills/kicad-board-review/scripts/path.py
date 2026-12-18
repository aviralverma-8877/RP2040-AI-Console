import sys
exec(open(__import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), 'decap.py')).read().split("for net, caps")[0])
net=sys.argv[2]; src=sys.argv[3]
G,PN=graph(net)
D=dij(G,PN[src])
for k in sorted(PN):
    print(k, round(min(D.get(x,1e9) for x in PN[k]),1), end=' | ')
