import re, math, sys
from collections import defaultdict
TOK = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')
def parse_tokens(t):
    stack=[[]]
    for x in t:
        if x=='(':
            stack.append([])
        elif x==')':
            l=stack.pop(); stack[-1].append(l)
        else:
            stack[-1].append(x[1:-1] if x.startswith('"') else x)
    return stack[0][0]
def load(path):
    return parse_tokens(TOK.findall(open(path,encoding='utf8').read()))
def find(n,name): return [c for c in n if isinstance(c,list) and c and c[0]==name]
def one(n,name):
    r=find(n,name); return r[0] if r else None
def prop(fp,k):
    for p in find(fp,'property'):
        if p[1]==k: return p[2]
    return ''
def rot(x,y,a):
    r=math.radians(a); return (x*math.cos(r)+y*math.sin(r), -x*math.sin(r)+y*math.cos(r))
class Pad: pass
def pads(tree):
    out=[]
    for fp in find(tree,'footprint'):
        ref=prop(fp,'Reference'); at=one(fp,'at'); fx,fy=float(at[1]),float(at[2]); fa=float(at[3]) if len(at)>3 else 0
        fl=one(fp,'layer')[1]
        for p in find(fp,'pad'):
            P=Pad(); P.ref=ref; P.num=p[1]; P.type=p[2]; P.shape=p[3]
            pa=one(p,'at'); lx,ly=float(pa[1]),float(pa[2]); P.ang=float(pa[3]) if len(pa)>3 else 0
            dx,dy=rot(lx,ly,fa); P.x=fx+dx; P.y=fy+dy
            sz=one(p,'size'); P.w,P.h=float(sz[1]),float(sz[2])
            P.layers=one(p,'layers')[1:]
            n=one(p,'net'); P.net=n[-1] if n else ''
            d=one(p,'drill'); P.drill=d[1:] if d else None
            P.fpang=fa; P.fplayer=fl; P.raw=p
            out.append(P)
    return out
def padbox(P):
    # returns half extents in board axes (approx, for rotation multiples of 90)
    a=(P.ang)%180
    if abs(a-90)<1: return P.h/2,P.w/2
    return P.w/2,P.h/2
