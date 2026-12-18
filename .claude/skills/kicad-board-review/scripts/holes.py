import sys, math
exec(open(__import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), 'conn.py')).read().split('# union find')[0])
from shapely.geometry import Point, LineString
from shapely import affinity
holes=[]
for P in PADS:
    if P.drill:
        d=P.drill
        if d[0]=='oval':
            dx,dy=float(d[1]),float(d[2]); r=min(dx,dy)/2
            g=LineString([(P.x-dx/2+r,P.y),(P.x+dx/2-r,P.y)]).buffer(r) if dx>=dy else LineString([(P.x,P.y-dy/2+r),(P.x,P.y+dy/2-r)]).buffer(r)
            if P.ang: g=affinity.rotate(g,-P.ang,origin=(P.x,P.y))
        else: g=Point(P.x,P.y).buffer(float(d[0])/2)
        holes.append((g,f'{P.ref}.{P.num}',P.type))
for (p,d,dr,n) in VIA: holes.append((Point(p).buffer(dr/2),f'via{p}','via'))
m=sorted((round(holes[i][0].distance(holes[j][0]),3),holes[i][1],holes[j][1]) for i in range(len(holes)) for j in range(i+1,len(holes)) if holes[i][0].distance(holes[j][0])<0.5 and holes[i][1].split('.')[0]!=holes[j][1].split('.')[0] or (holes[i][0].distance(holes[j][0])<0.5 and 'via' in holes[i][1]+holes[j][1]))
print('hole pairs <0.5mm:',m)
# via-to-pad copper / hole to copper of other nets
from shapely.ops import unary_union
bad=[]
for g,name,t in holes:
    for gg,L,n,dd,k in items:
        if k[0] in('seg','via','pad') and gg.distance(g)<0.305:
            # skip own
            if (k[0]=='via' and name==f'via{k[1]}') or (k[0]=='pad' and name==f'{k[1]}.{k[2]}'): continue
            # same net ok? hole_clearance applies to any copper of other net
            nn=[it[2] for it in items if (it[4][0]=='via' and name==f'via{it[4][1]}') or (it[4][0]=='pad' and name==f'{it[4][1]}.{it[4][2]}')]
            if nn and nn[0]==n: continue
            bad.append((round(gg.distance(g),3),name,dd,n))
print('hole-to-other-net-copper <0.305:',sorted(set(bad))[:20])
