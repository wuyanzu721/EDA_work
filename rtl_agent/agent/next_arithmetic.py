"""Unsigned datapath proposals for combinational next-state assignments."""
import re

from .arithmetic import IDENT, mask_comments


# Numeric or direct parameter widths, including e.g. "reg [W-1:0] q = 0, d;".
# Never resolve a parameter to a literal in the synthesized expression.
_RANGE = rf"\[\s*(\d+|{IDENT}\s*-\s*1)\s*:\s*0\s*\]"
_DECL = re.compile(rf"\b(?:reg|logic|wire|input\s+(?:wire\s+|logic\s+)?)\s*{_RANGE}\s*"
                   rf"({IDENT})\b(?:\s*=\s*(?:\d+'[bhd][a-fA-F0-9_]+|\d+))?"
                   rf"(?:\s*,\s*(?!input\b|output\b|inout\b)({IDENT})\b)?(?=\s*[,;)])")
_ASSIGN = re.compile(rf"\b({IDENT})\s*=\s*(({IDENT})\s*\+\s*(?:"
                     rf"\(\s*({IDENT})\s*-\s*({IDENT})\s*\)|({IDENT})))\s*;")


def _widths(code):
    defaults = {m[1]: int(m[2]) for m in re.finditer(
        rf"\bparameter\s+(?:integer\s+)?({IDENT})\s*=\s*(\d+)\s*[,;)]", code)}
    widths = {}
    for decl in _DECL.finditer(code):
        upper = re.sub(r"\s+", "", decl[1])
        width = int(upper)+1 if upper.isdigit() else defaults.get(upper[:-2])
        for name in decl.groups()[1:]:
            if name:
                value = (upper, width)
                widths[name] = value if widths.get(name, value) == value else None
    return widths


def _split(word, step, cut):
    # For B=2^cut, high = (word // B) + ((word % B + step) // B).
    # Keep the full step (including any bits above cut). Use a sized power
    # of two so the concatenation is well-defined and no divider is needed.
    block = f"{cut+1}'d{1 << cut}"
    upper = f"(({word} >> {cut}) + ((({word} % {block}) + {step}) >> {cut}))"
    return f"{{{upper}, {cut}'({word} + {step})}}"


def candidates(src, limit=8):
    code = mask_comments(src)
    if (limit <= 0 or len(re.findall(r"\bmodule\b", code)) != 1
            or not re.search(r"\balways\s*@\s*(?:\*|\(\s*\*\s*\))", code)
            or re.search(r"\b(?:signed|function|task)\b|\\|\x60(?!(?:timescale|default_nettype|resetall)\b)", code)):
        return
    widths = _widths(code)
    integers = set()
    for names in re.findall(rf"\binteger\s+({IDENT}(?:\s*,\s*{IDENT})*)\s*;", code):
        integers.update(re.split(r"\s*,\s*", names))
    for match in _ASSIGN.finditer(code):
        dst, _, word, add, sub, step = match.groups()
        shape = widths.get(dst)
        if not shape or shape != widths.get(word) or not shape[1] or not 4 <= shape[1] <= 128:
            continue
        start, end = match.span(2)
        if src[start:end] != code[start:end]:
            continue
        options = []
        if add and widths.get(add) and widths.get(sub):
            # Entire unsigned RHS: changes are modular at the assignment width.
            options = [("add_first", f"({word} + {add}) - {sub}"),
                       ("sub_first", f"({word} - {sub}) + {add}")]
        elif dst == word and (step in integers or widths.get(step)):
            width = shape[1]
            for cut in sorted({width//4, width//2-1, width//2, 3*width//4}):
                options.append((f"partition_{cut}", _split(word, step, cut)))
        for strategy, expr in options:
            yield f"next_{strategy}", src[:start] + expr + src[end:]
            limit -= 1
            if limit == 0:
                return
