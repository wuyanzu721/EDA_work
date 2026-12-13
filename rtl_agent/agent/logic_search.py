"""Bounded regrouping of flat logic expressions without changing the operator."""
from collections import Counter
from itertools import combinations
import re

from .arithmetic import IDENT, mask_comments


# Match a complete parenthesized expression or an entire assignment RHS.
# Keep repeated terms and exclude calls, variable indices, and mixed operators.
_ATOM = rf"(?:[!~]\s*)?{IDENT}(?:\s*\[\s*\d+\s*\])?"
_CHAIN = re.compile(
    rf"(?P<lhs>\(|(?<![=!<>+\-*/%&^|])=(?!=))\s*"
    rf"(?P<expr>{_ATOM}\s*(?P<op>&&|\|\||[&|^])\s*{_ATOM}"
    rf"(?:\s*(?P=op)\s*{_ATOM}){{1,14}})\s*(?P<end>[);])"
)


def _sites(src):
    code = mask_comments(src)
    if len(re.findall(r"\bmodule\b", code)) != 1 or re.search(
            r"\b(?:signed|function|task)\b|\\|\x60(?!(?:timescale|default_nettype|resetall)\b)", code):
        return
    for match in _CHAIN.finditer(code):
        if (match["lhs"] == "(") != (match["end"] == ")"):
            continue
        if match["lhs"] == "(" and re.search(r"[a-zA-Z0-9_$]\s*$", code[max(0, match.start()-50):match.start()]):
            continue
        lo, hi = match.span("expr")
        if code[lo:hi] != src[lo:hi]:
            continue
        terms = re.sub(r"\s+", "", match["expr"]).split(match["op"])
        yield lo, hi, match["op"], terms


def _key(op, a, b):
    return op, *sorted((a, b))


def _share(op, terms, counts):
    """Greedily form disjoint pairs reused across distinct sites."""
    left = list(terms)
    groups = []
    while len(left) > 1:
        # Use a canonical tie-break so different source orders still share a pair.
        a, b = min(combinations(left, 2), key=lambda p: (-counts[_key(op, *p)], _key(op, *p)))
        if counts[_key(op, a, b)] < 2:
            break
        left.remove(a)
        left.remove(b)
        groups.append("(" + f" {op} ".join(sorted((a, b))) + ")")
    return groups + left


def _balanced(op, terms):
    if len(terms) == 1:
        return terms[0]
    mid = len(terms)//2
    return f"({_balanced(op, terms[:mid])} {op} {_balanced(op, terms[mid:])})"


def candidates(src, limit=6):
    sites = list(_sites(src))
    if limit <= 0 or not sites or len(sites) > 96:
        return
    pairs = Counter()
    for _, _, op, terms in sites:
        pairs.update({_key(op, a, b) for a, b in combinations(terms, 2)})
    seen = {src}
    for strategy in ("shared", "balanced", "reverse", "ordered", "rotate_long", "reverse_balanced"):
        text = src
        for lo, hi, op, terms in reversed(sites):
            if strategy == "shared":
                ordered = _share(op, terms, pairs)
            elif strategy == "ordered":
                ordered = sorted(terms)
            elif strategy == "rotate_long":
                ordered = terms[1:] + terms[:1] if len(terms) >= 4 else terms
            elif strategy == "balanced":
                ordered = terms
            else:
                ordered = terms[::-1]
            if ordered == terms and strategy != "balanced":
                continue
            expr = (_balanced(op, ordered) if "balanced" in strategy
                    else f" {op} ".join(ordered))
            text = text[:lo] + expr + text[hi:]
        if text not in seen:
            yield strategy, text
            seen.add(text)
            if len(seen) > limit:
                break


def counter_candidates(src):
    """Partition a register's unit increments/decrements, preserving control."""
    from .arithmetic import _declarations
    from .structure_search import _width
    code = mask_comments(src)
    if (len(re.findall(r"\bmodule\b", code)) != 1 or not re.search(r"\b(?:pos|neg)edge\b", code)
            or re.search(r"\b(?:signed|function|task|generate|genvar)\b|\\|\x60", code)):
        return
    nets = _declarations(code)
    # A literal one and the same variable on both sides, with no indexing.
    pat = rf"\b({IDENT})\s*<=\s*(\1\s*([+\-])\s*(?:1|1'b1))\s*;"
    sites = {}
    for m in re.finditer(pat, code):
        name = m[1]
        width = _width(nets, name)
        if not width or not 4 <= width <= 128:
            continue
        if not re.search(rf"\b(?:reg|logic)\s*\[\s*{width-1}\s*:\s*0\s*\]\s*{re.escape(name)}\s*[;)]", code):
            continue
        sites.setdefault(name, []).append(m)
    for name, group in list(sites.items())[:2]:
        width = _width(nets, name)
        for cut in sorted({width//4, width//2, 3*width//4}):
            lo = f"{name}[{cut-1}:0]"
            hi = f"{name}[{width-1}:{cut}]"
            text = src
            for m in reversed(group):
                op = m[3]
                # Relational operators retain X for a partially unknown low
                # word. Truncate only after the full-width low sum/difference.
                flag = f"{lo} >= {cut}'d{(1 << cut)-1}" if op == "+" else f"{lo} < {cut}'d1"
                expr = f"{{{hi} {op} ({flag}), {cut}'({name} {op} 1'b1)}}"
                text = text[:m.start(2)] + expr + text[m.end(2):]
            yield f"step_{name}_{cut}", text
