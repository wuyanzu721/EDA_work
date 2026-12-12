"""Precompute unsigned sums across matched, private operand delay chains.

Yosys establishes connectivity and common capture controls. Source checks
restrict edits to adjacent nonblocking assignments with no other references.
The final consumer (including its carry and enable) stays at its original cycle.
"""
from itertools import combinations
import re

from .arithmetic import IDENT, _declarations, mask_comments
from .pipeline_guidance import prepare


def _pair(code, a, b, shape):
    """Locate two complete adjacent declarations or a shared declaration."""
    width = r'\s*'.join(map(re.escape, re.findall(r'\w+|[^\w]', shape)))
    reg = r'\breg\s*' + width + r'\s*'
    pat = reg + re.escape(a) + r'\s*(?:,|;\s*' + reg + r')\s*' + re.escape(b) + r'\s*;'
    return re.search(pat, code)


def _writes(code, a, b):
    enable = r'(?:if\s*\(\s*(' + IDENT + r')\s*\)\s*)?'
    rhs = r"(" + IDENT + r"|\d*'[dD]\d+|\d+|'0|1'b0)"
    def write(name):
        return enable + re.escape(name) + r'\s*<=\s*' + rhs + r'\s*;'
    # Anchor to the start of a statement list. Never remove an else,
    # a single-statement conditional body or a separately guarded write.
    pat = r'(?:\bbegin\b|;)\s*(' + write(a) + r'\s*' + write(b) + r')'
    for m in re.finditer(pat, code):
        yield m.span(1), m.groups()[1:]


def _name(a, b, reserved):
    suffix = ''
    for x, y in zip(reversed(a), reversed(b)):
        if x != y:
            break
        suffix = x + suffix
    name = 'sum' + suffix if suffix else 'sum_' + a
    while name in reserved:
        name += '_q'
    reserved.add(name)
    return name


def _plan(row, code, nets, reserved):
    if (row['status'] != 'recommended' or row['overlaps_prior_recommended']
            or row['signed'] or row['estimated_saved_bits'] <= 0):
        return None
    edits, names, relations = [], set(), []
    prev = None
    for stage in reversed(row['stages']):
        if len(stage['a_names']) != 1 or len(stage['b_names']) != 1:
            return None
        a, b = stage['a_names'][0], stage['b_names'][0]
        shape = nets.get(a, '')
        bounds = re.fullmatch(r'\[(\d+|[A-Za-z_]\w*-1):0\]', shape)
        if not bounds or nets.get(b) != shape or not all(re.fullmatch(IDENT, k) for k in (a, b)):
            return None
        decl = _pair(code, a, b, shape)
        if not decl:
            return None
        names.update((a, b))
        width = bounds[1][:-2] if bounds[1].endswith('-1') else str(int(bounds[1]) + 1)
        name = _name(a, b, reserved)
        relations.append((a, b, name, width))
        edits.append((*decl.span(), f'reg [{width}:0] {name};'))
        writes = list(_writes(code, a, b))
        if len(writes) != 2:
            return None
        reset, data = 0, 0
        for (start, end), (ena, x, enb, y) in writes:
            if ena != enb:
                return None
            if x in nets and y in nets:
                data += 1
                if prev:
                    if (x, y) != prev[:2]:
                        return None
                    value = prev[2]
                else:
                    if nets[x] != shape or nets[y] != shape:
                        return None
                    value = f'{x} + {y}'
            else:
                reset += 1
                if ena or stage['reset_sum'] is None:
                    return None
                if not width.isdigit():
                    # Don't bake elaborated nonzero reset values into parameterized RTL.
                    if not all(re.fullmatch(r"(?:0|'0|\d*'[bBdD]0+)", v) for v in (x, y)):
                        return None
                    value = "'d0"
                else:
                    if not all(re.fullmatch(r"(?:\d+|'0|\d*'[dD]\d+|1'b0)", v) for v in (x, y)):
                        return None
                    value = f"{int(width)+1}'d{stage['reset_sum']}"
            prefix = f'if ({ena}) ' if ena else ''
            edits.append((start, end, f'{prefix}{name} <= {value};'))
        if reset != 1 or data != 1:
            return None
        prev = (a, b, name)
    if not prev:
        return None
    a, b, name = prev
    pattern = (r'<=\s*(' + re.escape(a) + r'\s*\+\s*' + re.escape(b)
               + r')\s*(?:\+\s*' + IDENT + r'\s*)?;')
    consumer = re.search(pattern, code)
    if not consumer:
        return None
    edits.append((*consumer.span(1), name))
    # Even optimized-away taps, alternate branches and other assignments must
    # be accounted for. Reject ambiguous source aliases and hidden references.
    for token in re.finditer(IDENT, code):
        if token[0] in names and not any(i <= token.start() < j for i, j, _ in edits):
            return None
    return edits, relations


def candidates(cfg, src, top):
    code = mask_comments(src)
    if ('+' not in code or len(re.findall(r'\bmodule\b', code)) != 1
            or re.search(r'\b(?:signed|generate|function|task|initial)\b|\x60(?!timescale\b)|\\', code)):
        return
    report = prepare(cfg, src, top)
    nets, reserved = _declarations(code), set(re.findall(IDENT, code))
    plans = []
    for row in report['opportunities']:
        plan = _plan(row, code, nets, reserved)
        if plan:
            plans.append((row, *plan))
    if not plans:
        return
    # Test the full set first, followed by individual chains and pairs.
    groups = [tuple(range(len(plans)))]
    for size in (1, 2):
        groups.extend(combinations(range(min(6, len(plans))), size))
    for group in list(dict.fromkeys(groups))[:12]:
        edits = sorted(edit for i in group for edit in plans[i][1])
        if any(x[1] > y[0] for x, y in zip(edits, edits[1:])):
            continue
        rtl = src
        for start, end, value in reversed(edits):
            rtl = rtl[:start] + value + rtl[end:]
        evidence = {'chain_ids': [plans[i][0]['id'] for i in group],
                    'sum_relations': [r for i in group for r in plans[i][2]],
                    'estimated_saved_bits': sum(plans[i][0]['estimated_saved_bits'] for i in group),
                    'source_sha256': report['source_sha256']}
        yield 'precompute_' + '_'.join(str(i) for i in group), rtl, evidence


def expose_sums(src, relations, original):
    """Append proof-only observation ports, leaving all design logic intact."""
    code = mask_comments(src)
    header = re.search(r'\bmodule\b[^;]*\binput\b[^;]*?(\))\s*;', code)
    end = re.search(r'\bendmodule\b', code)
    if not header or not end or 'rtlopt_observe_' in src or len(re.findall(r'\bmodule\b', code)) != 1:
        return None
    ports, assigns = [], []
    for i, (a, b, name, width) in enumerate(relations):
        if not all(re.fullmatch(IDENT, n) for n in (a, b, name)) or not re.fullmatch(r'\d+|' + IDENT, width):
            return None
        port = f'rtlopt_observe_{i}'
        ports.append(f', output wire [{width}:0] {port}')
        expr = f'{a} + {b}' if original else name
        assigns.append(f'assign {port} = {expr};\n')
    return (src[:header.start(1)] + ''.join(ports) + src[header.start(1):end.start()]
            + ''.join(assigns) + src[end.start():])
