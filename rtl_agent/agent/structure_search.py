"""Small deterministic portfolios for repeated combinational arithmetic.

Keep the source interface and control logic. Only emit proposals for the
strict full-metric pipeline. These patterns cover a subset of unsigned RTL.
"""
from collections import defaultdict
from itertools import combinations
import re

from .arithmetic import IDENT, _declarations, mask_comments


def _replace(src, edits):
    for start, end, value in sorted(edits, reverse=True):
        src = src[:start] + value + src[end:]
    return src


def _subsets(n):
    """Sample both dense sharing and a local pair plus a separated use."""
    ids = tuple(range(n))
    yield ids
    yield ids[::2]
    yield ids[1::2]
    yield ids[:n//2]
    yield ids[n//2:]
    for i in ids:
        yield (i,)
    for group in combinations(ids, 3):
        a, b, c = group
        if b == a + 1 or c == b + 1:
            yield group


def _width(nets, name):
    m = re.fullmatch(r'\[(\d+):0\]', nets.get(name, ''))
    return int(m[1]) + 1 if m else None


def _subtractions(code, nets):
    # Parenthesized unsigned difference with an explicit zero extension.
    # Keep the entire left operand, including unknown high bits.
    typed = (r"\(\s*\(\s*(" + IDENT + r")\s*\)\s*-\s*\(\s*(\d+)\s*'"
             r"\s*\(\s*\$unsigned\s*\(\s*(" + IDENT + r")\s*\)\s*\)\s*\)\s*\)")
    for m in re.finditer(typed, code):
        lhs, size, rhs = m.groups()
        width = _width(nets, lhs)
        if width == int(size) and 0 < (_width(nets, rhs) or 0) <= width:
            yield lhs, rhs, m.span()
    # Plain unsigned continuous assignments, without casts or part-selects.
    plain = (r"\bassign\s+(" + IDENT + r")\s*=\s*((" + IDENT + r")\s*-\s*("
             + IDENT + r"))\s*;")
    for m in re.finditer(plain, code):
        dest, _, lhs, rhs = m.groups()
        if all(_width(nets, k) for k in (dest, lhs, rhs)):
            yield lhs, rhs, m.span(2)


def _share_negation(src, code, nets):
    groups = defaultdict(list)
    for lhs, rhs, (start, end) in _subtractions(code, nets):
        groups[rhs].append((start, end, f'({lhs} + (-{rhs}))'))
    for sites in sorted(groups.values(), key=len, reverse=True):
        if len(sites) < 2:
            continue
        sites.sort()
        # Very long chains get a bounded set of evenly spaced single sites.
        if len(sites) > 12:
            sites = [sites[i * (len(sites)-1) // 11] for i in range(12)]
        for indices in _subsets(len(sites)):
            suffix = '_'.join(str(i) for i in indices)
            yield 'share_neg_' + suffix, _replace(src, [sites[i] for i in indices])


def _normalize_additions(code, nets):
    # Orient pairs of commuted whole RHS additions consistently. Do not
    # reorder longer expressions, function calls, casts or side effects.
    part = r'\s*\[\s*(?:\d+|' + IDENT + r'\s*-\s*\d+)\s*:\s*0\s*\]'
    operand = r'(' + IDENT + r'(?:' + part + r')?)'
    pat = r'(?<![=!<>])=(?!=)\s*' + operand + r'\s*\+\s*' + operand + r'\s*;'
    edits, pairs = [], set()
    order = {k: i for i, k in enumerate(nets)}
    for m in re.finditer(pat, code):
        a, b = (re.sub(r'\s+', '', v) for v in m.groups())
        if not all(x.split('[')[0] in nets for x in (a, b)):
            continue
        pairs.add((a, b))
        if order[a.split('[')[0]] > order[b.split('[')[0]]:
            edits.append((m.start(1), m.end(2), f'{b} + {a}', a, b))
    return [(i, j, text) for i, j, text, a, b in edits if (b, a) in pairs]


def _bit_equality(code):
    # In an if condition, !(p ^ q) preserves == for two single-bit selects,
    # including unknowns. Never apply this rule to wider operands.
    bit = r'(' + IDENT + r'\s*\[\s*(?:\d+|' + IDENT + r'\s*-\s*\d+)\s*\])'
    pat = r'\bif\s*\(\s*(' + bit + r'\s*==\s*' + bit + r')\s*\)'
    return [(m.start(1), m.end(1), f'!({m[2]} ^ {m[3]})') for m in re.finditer(pat, code)]


def _cuts(width):
    for split in dict.fromkeys((width//2, width//3, 2*width//3, 3, width//4, 3*width//4)):
        yield (split,)
    # Also try three groups with balanced cuts or a narrow central block.
    mid = (width + 1) // 2
    for hi, lo in ((2*width//3, width//3), (mid, mid//2), (mid, mid - max(1, mid//4)),
                   (mid + max(1, mid//4), mid)):
        if 0 < lo < hi < width:
            yield hi, lo


def _zero_expression(value, upper, cuts):
    masks = ["({(" + upper + "+1){1'b1}} << " + str(k) + ")" for k in cuts]
    terms = [f'({value} & {masks[0]}) == 0']
    if len(masks) == 2:
        terms.append(f'({value} & ~{masks[0]} & {masks[1]}) == 0')
    terms.append(f'({value} & ~{masks[-1]}) == 0')
    return '(' + ' && '.join(terms) + ')'


def _zero_groups(src, code, nets):
    # Restrict the equality to an entire condition. A mask stays valid even
    # when an override makes the vector narrower than the selected split.
    pat = (r'\bif\s*\(\s*(((' + IDENT + r')\s*\[\s*(\d+|' + IDENT
           + r'\s*-\s*\d+)\s*:\s*0\s*\])\s*==\s*0)\s*\)')
    groups = defaultdict(list)
    for m in re.finditer(pat, code):
        if m[3] in nets:
            groups[re.sub(r'\s+', '', m[4])].append(m)
    additions = _normalize_additions(code, nets)
    equality = _bit_equality(code)
    for upper, tests in sorted(groups.items(), key=lambda item: -len(item[1])):
        if upper.isdigit():
            width = int(upper) + 1
        else:
            name, offset = upper.split('-')
            default = re.search(r'\bparameter\s+' + re.escape(name) + r'\s*=\s*(\d+)\s*[,;)]', code)
            if not default:
                continue
            width = int(default[1]) - int(offset) + 1
        if not 4 <= width <= 4096:
            continue
        for cuts in _cuts(width):
            split = '_'.join(map(str, cuts))
            edits = [(m.start(1), m.end(1), _zero_expression(m[2], upper, cuts)) for m in tests]
            yield f'split_zero_{split}', _replace(src, edits)
            if additions:
                yield f'split_zero_{split}_ordered', _replace(src, edits + additions)
            if equality:
                yield f'split_zero_{split}_xor', _replace(src, edits + additions + equality)


def candidates(src, top, limit=64):
    code = mask_comments(src)
    if (limit <= 0 or len(re.findall(r'\bmodule\b', code)) != 1
            or not re.search(r'\bmodule\s+' + re.escape(top) + r'\b', code)
            or re.search(r'\b(?:signed|function|task|generate|posedge|negedge|genvar)\b|\x60|\\', code)):
        return
    nets = _declarations(code)
    seen = set()
    for generate in (_zero_groups, _share_negation):
        for name, rtl in generate(src, code, nets):
            rtl = re.sub(r'[ \t]+$', '', rtl, flags=re.M)
            if rtl in seen or rtl == src:
                continue
            seen.add(rtl)
            yield name, rtl
            if len(seen) == limit:
                return
