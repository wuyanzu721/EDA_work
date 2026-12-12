"""Optional two-stage offline search for small unsigned datapaths."""
from itertools import islice, zip_longest
import os
import re

from .arithmetic import IDENT, _declarations, mask_comments
from .comb_portfolio import _increments
from .structure_search import _zero_expression, _width, candidates as structure_candidates
from .synth import metric_score
from .util import write_json

FIRST_LIMIT = 12
CHILD_LIMIT = 8
PARENT_LIMIT = 3


def _rotations(code, nets):
    name = f"({IDENT})"
    prefix = rf"\bassign\s+{name}\s*=\s*"
    # A double-width word supports a rotate with a single shifter. Preserve
    # the original zero for oversized counts, including non-power-of-two widths.
    rotate = (prefix + rf"(\(\s*{name}\s*>>\s*{name}\s*\)\s*\|\s*"
              + rf"\(\s*{name}\s*<<\s*\(\s*(\d+)\s*-\s*{name}\s*\)\s*\))\s*;")
    for match in re.finditer(rotate, code):
        dst, _, data, count, other, size, shift = match.groups()
        w = _width(nets, data)
        bits = _width(nets, count)
        if (not w or not bits or bits > 30 or data != other or count != shift
                or w != int(size) or w != _width(nets, dst) or w > 4096):
            continue
        # The original OR converts any selected Z to X even for count=0.
        word = f"(({{{data}, {data}}} >> {count}) | 1'b0)"
        if (1 << bits) - 1 > w:
            yield "rotate_guard", match.span(2), f"({count} > {w}) ? {w}'b0 : {word}"
            yield "rotate_limit", match.span(2), f"({count} < {w+1}) ? {word} : {w}'b0"
        else:
            yield "rotate", match.span(2), word


def _local(code, nets):
    name = f"({IDENT})"
    prefix = rf"\bassign\s+{name}\s*=\s*"
    yield from _rotations(code, nets)
    for match in re.finditer(prefix + rf"({name}\s*\+\s*{name}\s*\+\s*{name})\s*;", code):
        dst, _, a, b, c = match.groups()
        widths = {_width(nets, x) for x in (dst, a, b, c)}
        if None in widths or len(widths) != 1:
            continue
        for x, y, z in ((a, c, b), (b, c, a), (b, a, c)):
            yield "sum_order", match.span(2), f"({x} + {y}) + {z}"
    for match in re.finditer(prefix + rf"({name}\s*\*\s*{name}\s*\+\s*{name})\s*;", code):
        dst, _, a, b, c = match.groups()
        if all(_width(nets, x) for x in (dst, a, b, c)):
            for expr in (f"{b} * {a} + {c}", f"{c} + {a} * {b}", f"{c} + {b} * {a}"):
                yield "mac_order", match.span(2), expr
    for match in re.finditer(prefix + rf"\(\s*({name}\s*==\s*0)\s*\)\s*;", code):
        dst, _, x = match.groups()
        w = _width(nets, x)
        if nets.get(dst) == "" and w and 4 <= w <= 4096:
            yield "zero_reduce", match.span(2), f"~|{x}"
            for cut in sorted({w//3, w//2, w*2//3}):
                yield "zero_mask", match.span(2), _zero_expression(x, str(w-1), (cut,))
    # Keep the conditional outside the arithmetic. Moving it inside an
    # addition can change merged bits when the selector is unknown.
    arm = rf"\(\s*{name}\s*\+\s*{name}\s*\)"
    for match in re.finditer(rf"\?\s*({arm}\s*:\s*{arm})\s*;", code):
        _, a, b, c, d = match.groups()
        if a == c and all(_width(nets, x) for x in (a, b, d)):
            for expr in (f"({b} + {a}) : ({d} + {a})",
                         f"({b} + {a}) : ({a} + {d})", f"({a} + {b}) : ({d} + {a})"):
                yield "branch_order", match.span(1), expr


def edits(src, rotate_only=False):
    if rotate_only and (">>" not in src or "<<" not in src):
        return
    code = mask_comments(src)
    if (len(re.findall(r"\bmodule\b", code)) != 1 or
            re.search(r"\b(?:signed|function|task|generate|genvar)\b|\\|\x60", code)):
        return
    nets = _declarations(code)
    generate = _rotations if rotate_only else _local
    for label, (lo, hi), replacement in generate(code, nets):
        yield label, src[:lo] + replacement + src[hi:]
    if rotate_only:
        return
    choices = _increments(src)
    for k, text in choices.get("increment", []):
        yield "increment_" + k, text
    # Match parameterized zero checks independently of whether a parent
    # has already changed the increment expression in another assignment.
    for match in re.finditer(rf"\(\s*({IDENT})\s*==\s*0\s*\)", code):
        x = match[1]
        bounds = re.fullmatch(rf"\[({IDENT}-1):0\]", nets.get(x, ""))
        if bounds:
            for cut in (2, 4, 6, 8, 10, 12, 16, 20):
                expr = _zero_expression(x, bounds[1], (cut,))
                yield "zero_param", src[:match.start()] + expr + src[match.end():]


def next_edits(src, top):
    yield from edits(src)
    yield from structure_candidates(src, top, limit=16)


def _metrics(m):
    alt = getattr(m, "alt", None)
    if not m or not m.ok or not alt or not alt.ok:
        return None
    values = (m.area, m.delay, alt.area, alt.delay)
    return None if None in values else values


def parents(base, candidates, mode):
    """Pareto filter, then keep balanced, area and timing representatives."""
    ref = _metrics(base)
    if not ref:
        return []
    pool = {}
    for c in candidates:
        point = _metrics(c.synth)
        if (point and c.status in ("verified", "not-better", "no-gain")
                and point != ref and any(x < y for x, y in zip(point, ref))):
            pool.setdefault(point, c)

    def dominates(p, q):
        return p != q and all(x <= y for x, y in zip(p, q))

    front = [p for p in pool if not any(dominates(q, p) for q in pool)]
    if not front:
        return []
    def balance(p):
        m = pool[p].synth
        return max(metric_score(m, base), metric_score(m.alt, base.alt))

    ordered = sorted(front, key=balance)
    chosen = [ordered[0]]
    if mode == "frontier":
        for axis in (0, 1):
            best = min(ordered, key=lambda p: max(p[i]/max(ref[i], 1e-9) for i in (axis, axis+2)))
            if best not in chosen:
                chosen.append(best)
        chosen.extend(p for p in ordered if p not in chosen)
    return [pool[p] for p in chosen[:PARENT_LIMIT]]


def run(st, evaluate):
    mode = st.cfg.transfer_search
    seen = {st.src, *(c.text for c in st.candidates)}
    def propose(parent, edit):
        label, text = edit
        if text in seen:
            return False
        seen.add(text)
        c = st.new_cand("arithmetic:transfer_" + label, parent=parent, strategy="arithmetic")
        c.text = text
        c.plan = "Unsigned local rewrite: " + label
        st.pending.append(c)
        return True

    for edit in edits(st.src):
        propose(None, edit)
        if len(st.pending) >= FIRST_LIMIT:
            break
    evaluate(st)
    seeds = parents(st.base, st.candidates, mode) if mode != "first" else []
    rows = [{"id": c.id, "status": c.status, "metrics": _metrics(c.synth)} for c in seeds]
    streams = [islice(next_edits(c.text, st.top), 32) for c in seeds]
    for group in zip_longest(*streams):
        for seed, edit in zip(seeds, group):
            if edit:
                propose(seed.id, edit)
            if len(st.pending) >= CHILD_LIMIT:
                break
        if len(st.pending) >= CHILD_LIMIT:
            break
    children = [c.id for c in st.pending]
    evaluate(st)
    write_json(os.path.join(st.outdir, "transfer_search.json"),
               {"mode": mode, "parents": rows, "children": children})
