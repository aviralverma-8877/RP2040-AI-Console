"""Set symbol/footprint fields (Value, MPN, Manufacturer, LCSC, Datasheet) and
BOM/position exclusions in a KiCad 10 schematic and PCB, as plain text edits.

usage: python -I set_fields.py FIELDS.json FILE.kicad_sch|FILE.kicad_pcb [...]

FIELDS.json:
{
  "lcsc_map": "path/to/lcsc_map.json",          # MPN -> LCSC, applied to every part with an MPN
  "set":      {"U4": {"Value": "...", "MPN": "...", "Manufacturer": "...", "Datasheet": "~"}},
  "exclude":  ["H1", "H2"]                       # exclude from BOM and position files
}

Only property values and the in_bom / in_pos_files flags (schematic) or the
attr flags (PCB) are changed. Missing properties are created by cloning an
existing hidden property block of the same symbol/footprint (fresh uuid on
the PCB). Wires, tracks, pads and nets are never touched.
Close KiCad before running; re-open and save afterwards.
"""
import json, os, re, sys, uuid


def block_end(s, i):
    """index just past the s-expression starting at s[i] == '('"""
    depth, j, n = 0, i, len(s)
    while j < n:
        c = s[j]
        if c == '"':
            j += 1
            while s[j] != '"':
                j += 2 if s[j] == '\\' else 1
        elif c == '(':
            depth += 1
        elif c == ')':
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    raise ValueError('unbalanced')


def q(v):
    return '"' + v.replace('\\', '\\\\').replace('"', '\\"') + '"'


def prop_span(blk, name):
    m = re.search(r'\(property ' + re.escape(q(name)) + r' ', blk)
    if not m:
        return None
    return m.start(), block_end(blk, m.start())


def set_prop(blk, name, value, pcb):
    sp = prop_span(blk, name)
    if sp:
        a, b = sp
        head = re.match(r'\(property "(?:[^"\\]|\\.)*" "(?:[^"\\]|\\.)*"', blk[a:b])
        return blk[:a] + f'(property {q(name)} {q(value)}' + blk[a + head.end():]
    # clone a hidden template property
    for tmpl in ('MPN', 'Datasheet', 'Description'):
        sp = prop_span(blk, tmpl)
        if sp and '(hide yes)' in blk[sp[0]:sp[1]]:
            break
    else:
        raise RuntimeError(f'no hidden template property to clone for {name}')
    a, b = sp
    t = blk[a:b]
    head = re.match(r'\(property "(?:[^"\\]|\\.)*" "(?:[^"\\]|\\.)*"', t)
    t = f'(property {q(name)} {q(value)}' + t[head.end():]
    if pcb:
        t = re.sub(r'\(uuid "[0-9a-f-]+"\)', f'(uuid "{uuid.uuid4()}")', t)
    indent = blk[blk.rfind('\n', 0, a) + 1:a]
    return blk[:b] + '\n' + indent + t + blk[b:]


def get_prop(blk, name):
    m = re.search(r'\(property ' + re.escape(q(name)) + r' "((?:[^"\\]|\\.)*)"', blk)
    return m.group(1) if m else ''


def items(s, pcb):
    """yield (start, end) of top-level placed symbols (sch) or footprints (pcb)"""
    pat = r'\n\t\(footprint "' if pcb else r'\n\t\(symbol\n'
    for m in re.finditer(pat, s):
        a = m.start() + 2
        yield a, block_end(s, a)


cfg = json.load(open(sys.argv[1], encoding='utf8'))
base = os.path.dirname(os.path.abspath(sys.argv[1]))
lmap = json.load(open(os.path.join(base, cfg['lcsc_map']), encoding='utf8'))
lmap.pop('_notes', None)
sets, excl = cfg.get('set', {}), set(cfg.get('exclude', []))

for path in sys.argv[2:]:
    pcb = path.endswith('.kicad_pcb')
    crlf = b'\r\n' in open(path, 'rb').read(4096)
    s = open(path, encoding='utf8').read()  # universal newlines -> '\n' internally
    out, last, log = [], 0, []
    for a, b in items(s, pcb):
        blk = s[a:b]
        ref = get_prop(blk, 'Reference')
        if not ref or ref.startswith('#'):
            continue
        new = blk
        for k, v in sets.get(ref, {}).items():
            if get_prop(new, k) != v:
                new = set_prop(new, k, v, pcb); log.append(f'{ref}.{k}={v}')
        mpn = get_prop(new, 'MPN')
        if ref not in excl and mpn in lmap and get_prop(new, 'LCSC') != lmap[mpn]:
            new = set_prop(new, 'LCSC', lmap[mpn], pcb); log.append(f'{ref}.LCSC={lmap[mpn]}')
        if ref in excl:
            if pcb:
                m = re.search(r'\(attr([^()]*)\)', new)
                flags = set(m.group(1).split()) if m else set()
                want = flags | {'exclude_from_pos_files', 'exclude_from_bom'}
                if want != flags:
                    order = [f for f in m.group(1).split()] if m else []
                    order += [f for f in ('exclude_from_pos_files', 'exclude_from_bom') if f not in flags]
                    new = new[:m.start()] + '(attr ' + ' '.join(order) + ')' + new[m.end():] if m else new
                    log.append(f'{ref}.attr+exclude')
            else:
                for flag in ('in_bom', 'in_pos_files'):
                    if f'({flag} yes)' in new[:new.find('(property')]:
                        new = new.replace(f'({flag} yes)', f'({flag} no)', 1); log.append(f'{ref}.{flag}=no')
        out.append(s[last:a]); out.append(new); last = b
    out.append(s[last:])
    result = ''.join(out)
    if result.count('(') != result.count(')'):
        sys.exit(f'{path}: parenthesis mismatch, not written')
    # write back with the file's original line endings
    open(path, 'w', encoding='utf8', newline='\r\n' if crlf else '\n').write(result)
    print(f'{os.path.basename(path)}: {len(log)} changes')
    for line in log:
        print('   ', line)
