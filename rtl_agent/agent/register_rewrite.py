"""Restricted unsigned register representations, always subject to proof."""
import re

from .arithmetic import IDENT, mask_comments, _declarations


def _edit(src, replacements):
    for start, end, value in sorted(replacements, reverse=True):
        src = src[:start] + value + src[end:]
    return re.sub(r'[ \t]+$', '', src, flags=re.M)


def _width(nets, name):
    m = re.fullmatch(r'\[(\d+):0\]', nets.get(name, ''))
    return int(m[1]) + 1 if m else 0


def _zero_flags(src, code, nets):
    # The entire RHS is a zero flag. Do not change the enclosing if/else:
    # if (!en) ... else ... and if (en) ... differ for X and Z.
    flags, decrements = [], []
    pattern = (r'\b(' + IDENT + r')\s*(?:<=|=)\s*((' + IDENT
               + r')\s*\?\s*0\s*:\s*1)\s*;')
    for match in re.finditer(pattern, code):
        flag, _, counter = match.groups()
        width = _width(nets, counter)
        if nets.get(flag) == '' and 2 <= width <= 256:
            flags.append((match.start(2), match.end(2), '~|' + counter))
    if not flags:
        return
    pattern = (r"\b(" + IDENT + r")\s*(?:<=|=)\s*(\1\s*-\s*1'b1)\s*;")
    for match in re.finditer(pattern, code):
        width = _width(nets, match[1])
        if 2 <= width <= 256:
            decrements.append((match.start(2), match.end(2),
                               f"{match[1]} + {width}'d{(1 << width)-1}"))
    yield 'zero_flags', _edit(src, flags)
    if decrements:
        yield 'zero_flags_wrap', _edit(src, flags + decrements)


def _negative_capture(src, code, nets):
    # Store the low W bits of a W+1 bit negated zero-extended value.
    # The omitted high bit is 1 iff the W-bit result is nonzero. The bypass
    # must require the operand MSB so it cannot introduce {1, 0...0}.
    pattern = (r"\b(?P<reg>" + IDENT + r")\s*<=\s*"
               r"(?:(?P<cond>\(\s*(?P<sign>" + IDENT + r")\s*&\s*(?P<x>" + IDENT
               + r")\s*\[\s*(?P<msb>\d+)\s*\]\s*\))\s*\?\s*"
               r"\{\s*1'b1\s*,\s*(?P=x)\s*\}\s*:\s*)?"
               r"~\s*\{\s*1'b0\s*,\s*(?P<data>" + IDENT + r")\s*\}\s*\+\s*1'b1\s*;")
    for m in re.finditer(pattern, code):
        reg, data = m['reg'], m['data']
        width = _width(nets, data)
        if not (2 <= width <= 256 and _width(nets, reg) == width + 1):
            continue
        if m['cond'] and (m['x'] != data or int(m['msb']) != width-1 or nets.get(m['sign']) != ''):
            continue
        symbol = re.escape(reg)
        decl = re.search(r'\breg\s*\[\s*\d+\s*:\s*0\s*\]\s*' + symbol + r'\s*;', code)
        reads = list(re.finditer(r'\+\s*(' + symbol + r')\s*;', code))
        # Exactly one writer and only complete addition operands as readers.
        if not decl or not reads or len(re.findall(r'(?<![\w$])' + symbol + r'(?![\w$])', code)) != 2+len(reads):
            continue
        ext = reg + '_EXT'
        while ext in nets or re.search(r'\b' + re.escape(ext) + r'\b', code):
            ext += '_q'
        decl_text = (f"reg [{width-1}:0] {reg};\n    wire [{width}:0] {ext};\n"
                     f"    assign {ext} = {{|{reg}, {reg}}};")
        bypass = f"{m['cond']} ? {data} : " if m['cond'] else ''
        edits = [(*decl.span(), decl_text), (*m.span(), f"{reg} <= {bypass}~{data} + 1'b1;")]
        edits += [(*r.span(1), ext) for r in reads]
        yield 'compact_negative_' + reg, _edit(src, edits)


def candidates(src, top):
    code = mask_comments(src)
    if (len(re.findall(r'\bmodule\b', code)) != 1
            or not re.search(r'\bmodule\s+' + re.escape(top) + r'\b', code)
            or re.search(r'\b(?:signed|function|task|generate|initial)\b|\\', code)
            or re.search(r'\x60(?!timescale\b)', code)):
        return
    nets = _declarations(code)
    yield from _zero_flags(src, code, nets)
    yield from _negative_capture(src, code, nets)
