"""Read placed footprints from a .kicad_pcb (shared by bom_from_pcb.py / pos_to_jlc.py)."""
import re


def footprints(path):
    s = open(path, encoding='utf8').read()
    out = []
    for m in re.finditer(r'\n\t\(footprint "([^"]+)"', s):
        a = m.start() + 2
        depth, j = 0, a
        while True:  # find the end of this footprint block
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
                    break
            j += 1
        b = s[a:j + 1]
        get = lambda k: (re.search(r'\(property "%s" "((?:[^"\\]|\\.)*)"' % re.escape(k), b) or [None, ''])[1]
        at = re.search(r'\n\t\t\(at ([-\d.]+) ([-\d.]+)(?: ([-\d.]+))?\)', b)
        attr = re.search(r'\(attr([^()]*)\)', b)
        flags = set(attr.group(1).split()) if attr else set()
        out.append(dict(
            ref=get('Reference'), value=get('Value'), footprint=m.group(1),
            mpn=get('MPN'), manufacturer=get('Manufacturer'), lcsc=get('LCSC'),
            x=float(at[1]), y=float(at[2]), rot=float(at[3] or 0),
            side='top' if re.search(r'\n\t\t\(layer "F\.Cu"\)', b) else 'bottom',
            in_bom='exclude_from_bom' not in flags and '(dnp' not in b.split('(property')[0],
            in_pos='exclude_from_pos_files' not in flags))
    return out
