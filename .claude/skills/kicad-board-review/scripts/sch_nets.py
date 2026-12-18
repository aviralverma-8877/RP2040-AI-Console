exec(open(__import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), 'sch.py')).read().split("print('top-level")[0])
import math
libs={l[1]:l for l in find(find(tree,'lib_symbols')[0],'symbol')}
def libpins(lib):
    out=[]
    def walk(n,unit):
        for c in n:
            if isinstance(c,list) and c and c[0]=='symbol':
                m=re.search(r'_(\d+)_(\d+)$',c[1]); u=int(m.group(1)) if m else 0
                walk(c,u)
            elif isinstance(c,list) and c and c[0]=='pin':
                at=find(c,'at')[0]; num=find(c,'number')[0][1]; name=find(c,'name')[0][1]
                out.append((num,name,c[1],float(at[1]),float(at[2]),unit))
    walk(lib,0); return out
K=lambda x,y:(round(x,2),round(y,2))
points=collections.defaultdict(set)  # point -> items
pins=[]
for sy in find(tree,'symbol'):
    lid=find(sy,'lib_id')[0][1]; at=find(sy,'at')[0]; X,Y=float(at[1]),float(at[2]); A=float(at[3]) if len(at)>3 else 0
    mir=find(sy,'mirror'); mir=mir[0][1] if mir else ''
    unit=int(find(sy,'unit')[0][1]) if find(sy,'unit') else 1
    ref=prop(sy,'Reference'); val=prop(sy,'Value')
    for num,name,typ,px,py,u in libpins(libs[lid]):
        if u not in (0,unit): continue
        x,y=px,py
        if mir=='x': y=-y
        if mir=='y': x=-x
        a=math.radians(A); xr=x*math.cos(a)-y*math.sin(a); yr=x*math.sin(a)+y*math.cos(a)
        p=K(X+xr,Y-yr)
        pins.append((ref,num,name,typ,p,val,lid))
# union-find over points
par={}
def f(a):
    par.setdefault(a,a)
    while par[a]!=a: par[a]=par[par[a]]; a=par[a]
    return a
def u(a,b): par[f(a)]=f(b)
wires=[]
for w in find(tree,'wire'):
    pts=find(w,'pts')[0]; xy=[K(float(q[1]),float(q[2])) for q in find(pts,'xy')]
    wires.append(xy); u(xy[0],xy[1])
def onseg(p,a,b):
    (x,y),(x1,y1),(x2,y2)=p,a,b
    if abs((x2-x1)*(y-y1)-(y2-y1)*(x-x1))>1e-3: return False
    return min(x1,x2)-1e-3<=x<=max(x1,x2)+1e-3 and min(y1,y2)-1e-3<=y<=max(y1,y2)+1e-3
allpts=set([p for w in wires for p in w])|set(p[4] for p in pins)
labels=[]
for l in find(tree,'label'):
    at=find(l,'at')[0]; p=K(float(at[1]),float(at[2])); labels.append((l[1],p)); allpts.add(p)
ncs=[K(float(find(n,'at')[0][1]),float(find(n,'at')[0][2])) for n in find(tree,'no_connect')]
juncs=[K(float(find(n,'at')[0][1]),float(find(n,'at')[0][2])) for n in find(tree,'junction')]
for p in allpts|set(juncs):
    for a,b in wires:
        if onseg(p,a,b): u(p,a)
# names
for name,p in labels: u(p,('LABEL',name))
for ref,num,name,typ,p,val,lid in pins:
    f(p)
    if lid.startswith('power:') and val!='PWR_FLAG': u(p,('LABEL',val))
nets=collections.defaultdict(list)
for pin in pins: nets[f(pin[4])].append(pin)
names={}
for k in list(par):
    if isinstance(k[0],str) and k[0]=='LABEL': names.setdefault(f(k),set()).add(k[1])
lc=collections.Counter(n for n,p in labels)
print('LABEL COUNTS==1:',[n for n,c in lc.items() if c==1])
print('labels:',dict(lc))
# NC flags
ncset=set(ncs)
pinat=collections.defaultdict(list)
for pin in pins: pinat[pin[4]].append(pin)
print('\nNO_CONNECT flags:')
for p in ncs:
    on=[(a[0],a[1],a[2]) for a in pinat.get(p,[])]
    wired=[w for w in wires if p in w or onseg(p,*w)]
    print(' ',p,on,'WIRED!' if wired else '')
out=open(sys.argv[2] if len(sys.argv)>2 else 'sch_nets.txt','w')
for r,ps in sorted(nets.items(),key=lambda kv:str(sorted(names.get(kv[0],{''})))):
    real=[x for x in ps if not x[6].startswith('power:')]
    flg=[x for x in ps if x[5]=='PWR_FLAG']
    nm='/'.join(sorted(names.get(r,[])))
    out.write(f"{nm or '?'}{' [PWR_FLAG]' if flg else ''}: "+' '.join(f"{x[0]}.{x[1]}({x[2]}/{x[3]})" for x in real)+'\n')
