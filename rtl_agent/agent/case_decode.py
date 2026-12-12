"""Factor a dense group of constant case labels into a short decision tree.

Only plain combinational cases with fixed unsigned selectors are recognized.
Keep the outer membership check: decoding on selected bits alone would also
accept unlisted encodings, including some unknown and high-impedance inputs.
"""
from itertools import combinations
import re

from .arithmetic import IDENT, _declarations, mask_comments
from .structure_search import _width

_HEADER = re.compile(rf"\balways\s*@\s*\(\s*\*\s*\)\s*(?:begin\s+)?(case\s*\(\s*({IDENT})\s*\))")
_LABEL = re.compile(rf"\s*({IDENT})\s*:\s*")
_SIMPLE = re.compile(rf"({IDENT})\s*=(?!=)\s*([^;]+);")
_NESTED = re.compile(r"case\s*\([^()]+\)(?:(?!\b(?:case|casez|casex|endcase)\b).)*\bendcase\b", re.S)
_CONST = re.compile(rf"\blocalparam\s+({IDENT})\s*=\s*(\d+)'[bB]([01]+)\s*;")


def _arms(code, start, constants):
    """Read flat assignments or one opaque inner case, followed by a default."""
    result = []
    pos = start
    while len(result) <= 16:
        label = _LABEL.match(code, pos)
        if not label:
            return None
        tag = label[1]
        simple = _SIMPLE.match(code, label.end())
        if tag == "default":
            if (simple and re.match(r"\s*endcase\b", code[simple.end():])
                    and len({a[1] for a in result}) == len(result)):
                return result
            return None
        body = simple or _NESTED.match(code, label.end())
        if not body or tag not in constants:
            return None
        result.append((tag, constants[tag], label, body, simple[1] if simple else None))
        pos = body.end()
    return None


def _tree(selector, arms, bits, indent, src):
    if len(arms) == 1:
        body = arms[0][3]
        return indent + src[body.start():body.end()].strip()
    bit = bits[0]
    yes = [a for a in arms if a[1] & (1 << bit)]
    no = [a for a in arms if not a[1] & (1 << bit)]
    return "\n".join([f"{indent}if ({selector}[{bit}]) begin",
                      _tree(selector, yes, bits[1:], indent + "    ", src),
                      indent + "end else begin",
                      _tree(selector, no, bits[1:], indent + "    ", src),
                      indent + "end"])


def _factor(src, header, arms, width):
    selector = header[2]
    for depth in (3, 2):
        group = arms[-(1 << depth):]
        if len(group) != 1 << depth or group[0][4] is None or len({a[4] for a in group}) != 1:
            continue
        # A bijection onto the smaller code space guarantees nonempty children.
        bits = next((b for b in combinations(range(width), depth)
                     if len({tuple(a[1] >> i & 1 for i in b) for a in group}) == len(group)), None)
        if not bits:
            continue
        first = group[0][2].start(1)
        line = src[src.rfind("\n", 0, first)+1:first]
        indent = line if not line.strip() else " " * 12
        tree = _tree(selector, group, bits, indent + "    ", src)
        for expand in [None, *reversed(group)]:
            def predicate(arm):
                if arm is not expand:
                    return f"({selector} == {arm[0]})"
                terms = [("" if arm[1] >> i & 1 else "~") + f"{selector}[{i}]" for i in range(width)]
                return "(" + " & ".join(terms) + ")"

            labels = (",\n" + indent).join(map(predicate, group))
            replacement = f"{labels}: begin\n{tree}\n{indent}end"
            text = src[:first] + replacement + src[group[-1][3].end():]
            for arm in reversed(arms[:-len(group)]):
                label = arm[2]
                text = text[:label.start(1)] + predicate(arm) + text[label.end(1):]
            text = text[:header.start(1)] + "case (1'b1)" + text[header.end(1):]
            suffix = "eq" if expand is None else "bits_" + str(expand[1])
            yield f"group{len(group)}_{suffix}", text


def candidates(src, limit=8):
    code = mask_comments(src)
    if (limit <= 0 or len(re.findall(r"\bmodule\b", code)) != 1
            or re.search(r"\b(?:signed|function|task|generate|genvar|posedge|negedge|casex|casez)\b|\\|\x60", code)):
        return
    nets = _declarations(code)
    for header in _HEADER.finditer(code):
        width = _width(nets, header[2])
        if not width or not 2 <= width <= 8:
            continue
        constants = {m[1]: int(m[3], 2) for m in _CONST.finditer(code)
                     if int(m[2]) == width and len(m[3]) == width}
        arms = _arms(code, header.end(), constants)
        if not arms:
            continue
        for proposal in _factor(src, header, arms, width):
            yield proposal
            limit -= 1
            if not limit:
                return
