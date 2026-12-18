import re, sys, collections
sys.setrecursionlimit(100000)
s = open(sys.argv[1], encoding='utf8').read()
TOK = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')
def parse(toks):
    stack=[[]]
    for x in toks:
        if x=='(':
            stack.append([])
        elif x==')':
            c=stack.pop(); stack[-1].append(c)
        else:
            stack[-1].append(x[1:-1] if x.startswith('"') else x)
    return stack[0][0]
tree=parse(TOK.findall(s))
def find(n,name): return [c for c in n if isinstance(c,list) and c and c[0]==name]
def prop(n,k):
    for p in find(n,'property'):
        if p[1]==k: return p[2]
    return None
print('top-level kinds:', collections.Counter(c[0] for c in tree if isinstance(c,list)))
libs=find(find(tree,'lib_symbols')[0],'symbol')
print('lib_symbols:',[l[1] for l in libs])
syms=find(tree,'symbol')
for sy in syms:
    lid=find(sy,'lib_id')[0][1]
    at=find(sy,'at')[0][1:]
    flags={k:(find(sy,k)[0][1] if find(sy,k) else '') for k in ('in_bom','on_board','dnp')}
    inst=find(sy,'instances')
    iref=''
    if inst:
        txt=str(inst); m=re.findall(r"'reference', '([^']*)'",txt); iref=','.join(m)
    print(prop(sy,'Reference'),'|',iref,'|',prop(sy,'Value'),'|',prop(sy,'Footprint'),'|',prop(sy,'MPN'),'|',lid,'|',at,flags)
