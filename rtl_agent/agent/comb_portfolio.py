"""Bounded proposals for two unsigned combinational structures."""
import itertools
import re

from .arithmetic import IDENT, _declarations, mask_comments
from .synth import design_json


def _right_shift(module):
    """Confirm every mux path against a complete power-of-two right shift."""
    ports = module['ports']
    if len(ports) != 3 or module.get('parameter_default_values'):
        return None
    inputs = sorted((len(p['bits']), name) for name, p in ports.items() if p['direction'] == 'input')
    outputs = [name for name, p in ports.items() if p['direction'] == 'output']
    if len(inputs) != 2 or len(outputs) != 1:
        return None
    (levels, sel), (width, data) = inputs
    if levels not in (2, 3, 4, 5) or width != 2**levels:
        return None
    if any(p.get('signed') or p.get('upto') or p.get('offset') or not re.fullmatch(IDENT, n)
           for n, p in ports.items()):
        return None
    drivers = {}
    for cell in module['cells'].values():
        if cell['type'] == '$scopeinfo':
            continue
        if cell['type'] != '$mux':
            return None
        c = cell['connections']
        if len(c['S']) != 1 or any(len(c[k]) != len(c['Y']) for k in ('A', 'B')):
            return None
        for y, a, b in zip(c['Y'], c['A'], c['B']):
            if not isinstance(y, int) or y in drivers:
                return None
            drivers[y] = (c['S'][0], a, b)
    bits = ports[outputs[0]]['bits']
    control = ports[sel]['bits']
    order = []
    for _ in range(levels):
        if len(bits) != width or any(bit not in drivers for bit in bits):
            return None
        layer = [drivers[bit] for bit in bits]
        s = layer[0][0]
        if s not in control or any(m[0] != s for m in layer):
            return None
        idx = control.index(s)
        if idx in order:
            return None
        order.append(idx)
        bits = [m[1] for m in layer]
        shift = 1 << idx
        if [m[2] for m in layer] != bits[shift:] + ['0']*shift:
            return None
    if bits != ports[data]['bits']:
        return None
    return data, sel, outputs[0], width, tuple(reversed(order))


def _shift_info(st):
    if len(st.info.ports) != 3:
        return None
    design, _ = design_json(st.cfg, [st.rtl_file], st.top, flatten=True)
    found = _right_shift(design['modules'][st.top]) if design else None
    if not found or set(st.info.port_order) != set(found[:3]):
        return None
    return found


def _header(st, found):
    data, sel, out, width, order = found
    return [f"module {st.top}({', '.join(st.info.port_order)});", f"input [{width-1}:0] {data};",
            f"input [{len(order)-1}:0] {sel};", f"output [{width-1}:0] {out};"]


def high_zero(st, found=None):
    """Share the high shift guard on either/both of the last two bits.

    Shift by >=2 always clears them. Preserve the original stage order
    everywhere else, including the ternary's four-state merge semantics.
    """
    found = found or _shift_info(st)
    if not found:
        return
    data, sel, out, width, original = found
    if original != tuple(reversed(range(len(original)))):
        return
    names = [f'rtlopt_stage_{i}' for i in original if i]
    if set(names).intersection(st.info.port_order):
        return
    for mask in (1, 2, 3):
        lines = _header(st, found)
        lines.append(f"wire [{width-1}:0] {', '.join(names)};")
        prev = data
        for idx in original:
            dest = f'rtlopt_stage_{idx}' if idx else out
            for j in reversed(range(width)):
                pos = j + (1 << idx)
                upper = f'{prev}[{pos}]' if pos < width else "1'b0"
                rhs = f'{sel}[{idx}] ? {upper} : {prev}[{j}]'
                if idx == 0 and j >= width-2 and mask & (1 << (j-width+2)):
                    upper = f'{data}[{pos}]' if pos < width else "1'b0"
                    rhs = (f"(|{sel}[{len(original)-1}:1]) ? 1'b0 : "
                           f"{sel}[0] ? {upper} : {data}[{j}]")
                lines.append(f'assign {dest}[{j}] = {rhs};')
            prev = dest
        yield str(mask), '\n'.join(lines + ['endmodule', ''])


def _shifts(st):
    found = _shift_info(st)
    if not found:
        return {}
    data, sel, out, width, original = found
    header = _header(st, found)
    plans = {}
    guard = list(high_zero(st, found))
    if guard:
        plans['shift_high_zero'] = guard
    if any(f'rtlopt_level_{i}' in st.info.port_order for i in original):
        return plans
    orders = {'shift_order': [], 'shift_invert': []}
    for perm in itertools.islice(itertools.permutations(original), 12):
        for key in orders:
            lines, prev = list(header), data
            for bit in perm:
                shifted = f'({prev} >> {1 << bit})'
                expr = (f'{sel}[{bit}] ? {shifted} : {prev}' if key == 'shift_order'
                        else f'~{sel}[{bit}] ? {prev} : {shifted}')
                prev = f'rtlopt_level_{bit}'
                lines.append(f'wire [{width-1}:0] {prev} = {expr};')
            lines.extend([f'assign {out} = {prev};', 'endmodule'])
            orders[key].append((str(perm), '\n'.join(lines)+'\n'))
    return {**plans, **orders}


def _increments(src):
    code = mask_comments(src)
    if len(re.findall(r'\bmodule\b', code)) != 1 or re.search(r'\bsigned\b|\\|\x60', code):
        return {}
    nets = _declarations(code)
    pat = (r'\bassign\s+(' + IDENT + r')\s*=\s*((' + IDENT + r')\s*\+\s*(' + IDENT + r'))\s*;')
    for m in re.finditer(pat, code):
        dest, _, x, inc = m.groups()
        shape = nets.get(x, '')
        if nets.get(dest) != shape or nets.get(inc) != '':
            continue
        match = re.fullmatch(r'\[(\d+|[A-Za-z_]\w*-1):0\]', shape)
        if not match:
            continue
        w = match[1][:-2] if match[1].endswith('-1') else str(int(match[1])+1)
        expressions = [f'{inc} + {x}', f'{x} - {{{w}{{{inc}}}}}',
                       f"({{{x}, 1'b1}} + {inc}) >> 1", f"({{{x}, {inc}}} + 1'b1) >> 1"]
        add = [(str(i), src[:m.start(2)] + expr + src[m.end(2):]) for i, expr in enumerate(expressions)]
        plans = {'increment': add}
        zero = re.search(r'\(\s*' + re.escape(x) + r'\s*==\s*0\s*\)', code)
        if zero:
            tests = [f'(~|{x})']
            for cut in (2, 4, 6, 8, 10, 12, 16, 20):
                mask = '({' + w + "{1'b1}} << " + str(cut) + ')'
                tests.append(f'(({x} & {mask}) == 0 && ({x} & ~{mask}) == 0)')
            plans['zero_group'] = [(str(i), src[:zero.start()] + expr + src[zero.end():])
                                   for i, expr in enumerate(tests)]
        return plans
    return {}


def portfolio(st):
    if st.info.is_sequential:
        return {}
    return {**_shifts(st), **_increments(st.src)}
