"""The RTL optimization agent: state, graph nodes and routing.

    setup -> generate -> evaluate -+-> repair  -> evaluate ...
                                   +-> refine  -> evaluate ...
                                   +-> finalize -> END
"""

import hashlib
import os
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from . import prompts
from .feedback import candidate_feedback, context as feedback_context
from .graph import StateGraph, END
from .llm import LLMClient, LLMError, Usage
from .synth import analyze, course_eval, evaluate, gain_ok, area_gain, timing_kept, metric_score, rank_key
from .util import log, read_text, write_text, write_json
from .verify import Verifier
from .verilog_utils import extract_verilog, sanity_issues, count_lines

W_AREA, W_DELAY = 0.5, 0.3
BASELINE_KEY = (2, 1, W_AREA + W_DELAY)   # rank of "no candidate yet" (the original design)


class Candidate:
    def __init__(self, cid, origin, parent=None, depth=0, strategy=""):
        self.id = cid
        self.origin = origin
        self.parent = parent
        self.depth = depth            # repair depth
        self.strategy = strategy
        self.messages = []            # conversation that produced it
        self.response = ""
        self.text = None
        self.file = None
        self.plan = ""
        self.synth = None
        self.course = None            # unflattened course metrics (hierarchical designs only)
        self.verify = None
        self.status = "new"
        self.problem = ""
        self.repairable = False
        self.patch = None             # Application is distinct from correctness and PPA gain.
        self.guidance = None
        self.rtl_sha256 = None
        self.duplicate_of = None
        self.repair_contract = None

    def score(self, base):
        """Course-weighted 0.5*A/A0 + 0.3*D/D0 (lower is better)."""
        return metric_score(self.synth, base)

    def key(self, base):
        """Rank: area-reducing gains first, then delay-only gains, then everything else."""
        if not self.synth or not self.synth.ok:
            return (3, 1, float("inf"))
        if not gain_ok(self.synth, base):
            return (2, 1, self.score(base))
        return rank_key(self.synth, base)

    def summary(self):
        if self.synth and self.synth.ok:
            return f"{self.origin}: {self.synth.describe()} -> {self.status}"
        return f"{self.origin}: {self.status}"

    def to_dict(self):
        return {"id": self.id, "origin": self.origin, "parent": self.parent, "depth": self.depth,
                "strategy": self.strategy, "status": self.status, "problem": self.problem[:1500],
                "plan": self.plan, "synth": self.synth.to_dict() if self.synth else None,
                "course": self.course.to_dict() if self.course else None,
                "verify": self.verify.to_dict() if self.verify else None,
                "feedback": getattr(self, "feedback", None), "patch": self.patch, "guidance": self.guidance,
                "repair_contract": self.repair_contract,
                "rtl_sha256": self.rtl_sha256, "duplicate_of": self.duplicate_of}


class Budget:
    def __init__(self, max_calls=12, max_refine=3, max_repair=2, time_limit=1500, n_init=2,
                 patience=1, min_gain=0.005, resynth="full", resynth_seconds=30, allow_mem=False,
                 rescue_calls=4, allow_relaxed=True, accept="bounded", arithmetic=True, call_limit=None,
                 course_guard=True, metric="full"):
        self.metric = metric              # "full" (registers + longest-path delay) or "demo" (run_demo.sh)
        self.course_guard = course_guard
        self.call_limit = call_limit
        self.arithmetic = arithmetic
        self.allow_mem = allow_mem
        self.allow_relaxed = allow_relaxed
        self.accept = accept
        self.rescue_calls = rescue_calls
        self.resynth = resynth
        self.resynth_seconds = resynth_seconds
        self.max_calls = max_calls
        self.max_refine = max_refine
        self.max_repair = max_repair
        self.time_limit = time_limit
        self.n_init = n_init
        self.patience = patience
        self.min_gain = min_gain


class OptState:
    def __init__(self, cfg, rtl_file, top, outdir, budget, workdir=None, keep_work=False):
        self.course_tbs = []
        self.cfg = cfg
        self.rtl_file = os.path.abspath(rtl_file)
        self.src = read_text(self.rtl_file)
        self.top = top
        self.outdir = os.path.abspath(outdir)
        self.budget = budget
        self.keep_work = keep_work
        self.workdir = workdir or tempfile.mkdtemp(prefix=f"rtlagent_{top}_")
        self.usage = Usage()
        self.llm = LLMClient(cfg, self.usage, trace_dir=os.path.join(self.outdir, "llm"))
        self.info = None
        self.base = None
        self.base_course = None
        self.verifier = None
        self.candidates = []
        self.pending = []
        self.duplicate_rounds = 0
        self.best = None
        self.history = []
        self.refine_rounds = 0
        self.no_gain_rounds = 0
        self.round_best_before = None
        self.resynth_done = False
        self.resynth_sources = set()
        self.rescue_done = False
        self.t0 = time.time()
        self.error = ""
        self.stop_reason = ""
        self.final = None
        self.final_course = None
        self.final_verify = None
        self.final_tier = None
        self.trace = []

    # ------------------------------------------------------------------ helpers
    def elapsed(self):
        return time.time() - self.t0

    def best_score(self):
        if self.best is None:
            return W_AREA + W_DELAY          # baseline normalised score
        return self.best.score(self.base)

    def best_key(self):
        return BASELINE_KEY if self.best is None else self.best.key(self.base)

    def course_guarded(self):
        """Hierarchical inputs under the demo metric: run_demo.sh reports one module, not the design.
        Candidates must then not regress on that literal reading either.  (The full metric evaluates
        the whole flattened design, like the final acceptance, so the guard does not apply there.)"""
        b, c = self.base, self.base_course
        if getattr(self.budget, "metric", "demo") != "demo":
            return False
        if not self.budget.course_guard or not (b and c and c.ok):
            return False
        return bool(self.info and self.info.submodules) or c.area != b.area or c.ltp != b.ltp

    def course_problem(self, course):
        """None if `course` (literal, unflattened metrics) does not regress, else the reason."""
        bc = self.base_course
        if not course.ok:
            return f"course-literal synthesis failed: {course.error[:200]}"
        worse = []
        if course.area > bc.area + 1e-6:
            worse.append(f"literal area {course.area:.3f} > {bc.area:.3f}")
        if course.ltp > bc.ltp:
            worse.append(f"literal ltp {course.ltp} > {bc.ltp}")
        if course.hier_area is not None and bc.hier_area is not None and course.hier_area > bc.hier_area + 1e-6:
            worse.append(f"hierarchy area {course.hier_area:.3f} > {bc.hier_area:.3f}")
        return "; ".join(worse) or None

    def new_cand(self, origin, parent=None, depth=0, strategy=""):
        c = Candidate(f"c{len(self.candidates) + 1:02d}", origin, parent, depth, strategy)
        self.candidates.append(c)
        return c

    def budget_left(self):
        return (self.calls_left() > 0 and self.elapsed() < self.budget.time_limit
                and self.llm.available())

    def calls_left(self):
        limit = self.budget.max_calls
        if self.budget.call_limit is not None:
            limit = min(limit, self.budget.call_limit)
        return max(0, limit - self.usage.logical_calls)

    def thinking_for(self, kind, index=0):
        mode = self.cfg.llm_thinking
        if mode in ("on", "true", "1", "yes"):
            return True
        if mode in ("off", "false", "0", "no"):
            return False
        # auto: visible short analysis is enough normally; hidden reasoning only for the rescue call
        # when nothing has been verified yet (reasoning tokens are expensive and unbounded)
        return kind == "rescue"


# ---------------------------------------------------------------------- nodes
def node_arithmetic(st):
    from .arithmetic import candidates
    from .comb_portfolio import high_zero
    from .phase_counter import candidates as phase_candidates
    from .pipeline_rewrite import candidates as pipeline_candidates
    from .register_rewrite import candidates as register_candidates
    from .structure_search import candidates as structure_candidates
    strict = st.budget.metric == "full" and st.budget.accept == "proved" and not st.budget.allow_relaxed
    if strict:
        if st.info.is_sequential:
            for strategy, text in register_candidates(st.src, st.top):
                c = st.new_cand(f"arithmetic:{strategy}", strategy="arithmetic")
                c.text = text
                c.plan = ("Store the low bits of a captured negative operand and reconstruct its extension."
                          if strategy.startswith("compact_negative") else
                          "Simplify zero flags and try modular decrement without changing control flow.")
                st.pending.append(c)
            for strategy, text, evidence in pipeline_candidates(st.cfg, st.src, st.top):
                c = st.new_cand(f"arithmetic:{strategy}", strategy="arithmetic")
                c.text, c.guidance = text, evidence
                c.plan = ("Precompute full-width sums. Preserve the carry and output cycle. "
                          f"Estimated register bits saved: {evidence['estimated_saved_bits']}.")
                st.pending.append(c)
        else:
            if getattr(st.cfg, "case_decode", True):
                from .case_decode import candidates as decode_candidates
                for strategy, text in decode_candidates(st.src):
                    c = st.new_cand(f"arithmetic:decode_{strategy}", strategy="arithmetic")
                    c.text = text
                    c.plan = "Keep exact case membership and factor the selection tree inside valid labels."
                    st.pending.append(c)
            if getattr(st.cfg, "transfer_search", "rotate") == "rotate":
                from itertools import islice
                from .transfer_search import edits
                for strategy, text in islice(edits(st.src, rotate_only=True), 4):
                    c = st.new_cand(f"arithmetic:{strategy}", strategy="arithmetic")
                    c.text = text
                    c.plan = "Use a doubled word for rotate-right, preserving Z conversion and oversized counts."
                    st.pending.append(c)
            for strategy, text in high_zero(st):
                c = st.new_cand(f"arithmetic:high_zero_{strategy}", strategy="arithmetic")
                c.text = text
                c.plan = "Factor high shift controls for the top two bits of a logical right shift."
                st.pending.append(c)
        generate = phase_candidates if st.info.is_sequential else structure_candidates
        for strategy, text in generate(st.src, st.top):
            c = st.new_cand(f"arithmetic:{strategy}", strategy="arithmetic")
            c.text = text
            if st.info.is_sequential:
                c.plan = "Group enabled accumulator updates and try " + strategy
            elif strategy.startswith("share_neg_"):
                c.plan = "Rewrite selected subtractions as addition of a common negated operand. " + strategy
            else:
                c.plan = "Split a wide zero test into masked groups. " + strategy
            st.pending.append(c)
    for strategy, text in candidates(st.src, st.top):
        c = st.new_cand(f"arithmetic:{strategy}", strategy="arithmetic")
        c.text = text
        c.plan = "Unsigned carry fusion / block lookahead; original parameters and state retained"
        st.pending.append(c)
    logic = getattr(st.cfg, "logic_search", "fallback")
    if strict and (logic == "all" or (logic == "fallback" and not st.pending)):
        from .logic_search import candidates as logic_candidates, counter_candidates
        if st.info.is_sequential:
            for strategy, text in counter_candidates(st.src):
                c = st.new_cand(f"arithmetic:logic_{strategy}", strategy="arithmetic")
                c.text = text
                c.plan = "Split a unit counter update and compute carry or borrow in parallel."
                st.pending.append(c)
        for strategy, text in logic_candidates(st.src):
            c = st.new_cand(f"arithmetic:logic_{strategy}", strategy="arithmetic")
            c.text = text
            c.plan = "Regroup associative logic chains and expose common operand pairs."
            st.pending.append(c)
        if st.info.is_sequential and not st.pending and getattr(st.cfg, "next_arithmetic", True):
            from .next_arithmetic import candidates as next_candidates
            for strategy, text in next_candidates(st.src):
                c = st.new_cand(f"arithmetic:logic_{strategy}", strategy="arithmetic")
                c.text = text
                c.plan = "Reassociate unsigned arithmetic or partition a variable-step next-state sum."
                st.pending.append(c)


def node_setup(st):
    os.makedirs(st.outdir, exist_ok=True)
    info, err = analyze(st.cfg, [st.rtl_file], st.top, st.src)
    if info is None:
        st.error = f"cannot elaborate input: {err}"
        return
    st.info = info
    with ThreadPoolExecutor(2) as ex:
        f1 = ex.submit(evaluate, st.cfg, [st.rtl_file], st.top, st.budget.metric)
        f2 = ex.submit(course_eval, st.cfg, [st.rtl_file], st.top)
        st.base, st.base_course = f1.result(), f2.result()
    if not st.base.ok:
        st.error = f"baseline synthesis failed: {st.base.error}"
        return
    alt = getattr(st.base, "alt", None)
    log(f"baseline {st.top} [{st.budget.metric} metric]: {st.base.describe()}"
        + (f"; synth flow: {alt.describe()}" if alt is not None and alt.ok else "")
        + f" (demo script: area={st.base_course.area} ltp={st.base_course.ltp}); {info.summary()}", "setup")
    st.verifier = Verifier(st.cfg, info, [st.rtl_file], os.path.join(st.workdir, "verify"),
                           accept=st.budget.accept, course_tbs=st.course_tbs,
                           unknown_inputs=_check_unknown_inputs(st))
    ok, err = st.verifier.prepare()
    if not ok:
        st.error = f"reference simulation failed: {err}"
        return
    if st.verifier.gold.course_tbs:
        log("course stimuli used as strict acceptance check: "
            + ", ".join(t.kind.split(":", 1)[-1] for t in st.verifier.gold.course_tbs), "setup")
    for d in st.verifier.gold.dropped:
        log(f"provided testbench ignored: {d}", "setup")
    if st.verifier.event_sensitive:
        log(f"event-sensitive outputs: {st.verifier.event_sensitive}", "setup")


def _check_unknown_inputs(st):
    return ((st.budget.accept == 'proved' and not st.budget.allow_relaxed)
            or getattr(st.cfg, 'rewrite_mode', '') == 'comb-tool')


def _strategies(st):
    if st.info.is_sequential:
        # measured verified-gain rate per strategy: storage 25%, conservative/datapath ~17%, sequential 5%
        # flip-flops carry area under the full metric: try register reduction early
        order = (["conservative", "sequential", "storage", "datapath", "logic", "minimal"]
                 if st.budget.metric == "full" else ["conservative", "storage", "datapath", "logic", "minimal"])
        n = st.budget.n_init + 1          # sequential designs benefit most from extra diversity
    else:
        order = ["conservative", "datapath", "logic", "minimal"]
        n = st.budget.n_init
    if getattr(st.cfg,'pipeline_guidance',False) and st.info.is_sequential:
        order=['pipeline']+[s for s in order if s!='pipeline']
    return order[:max(1, n)]


def _call(st, cand, thinking, temperature=0.2):
    mode = getattr(st.cfg, "rewrite_mode", "whole")
    local = mode in ("local", "blocks", "blocks-json", "blocks-tool", "expressions-tool", "comb-tool")
    tool_mode = mode in ("blocks-tool", "expressions-tool", "comb-tool")
    if getattr(st.cfg,'pipeline_guidance',False) and mode!='whole':
        raise ValueError('pipeline guidance requires whole mode for coordinated register changes')
    repair_contract = None
    if local:
        from . import local_edit, block_edit, expression_edit, comb_edit
        editor = (comb_edit if mode == 'comb-tool' else expression_edit if mode == 'expressions-tool' else
                  block_edit if mode in ("blocks", "blocks-json", "blocks-tool") else local_edit)
        parent = next((c for c in st.candidates if c.id == cand.parent), None)
        source = parent.text if parent is not None and parent.text else st.src
        if (mode == 'blocks-tool' and parent is not None and cand.origin.startswith('repair')
                and parent.status in ('fail-sim', 'fail-formal', 'fail-compile', 'synth-error')
                and getattr(st.cfg, 'anchored_repair', True)):
            from . import repair_scope
            try:
                repair_contract = repair_scope.build(st.src, source, parent)
                cand.repair_contract = repair_contract
            except ValueError as e:
                cand.status, cand.problem, cand.repairable = 'format', '[local patch] ' + str(e), False
                cand.feedback = candidate_feedback(cand, st.base)
                write_json(os.path.join(st.outdir, 'candidates', f'{cand.id}.json'), cand.to_dict())
                return
        diagnosis = parent or next((c for c in reversed(st.candidates)
                                    if c is not cand and c.status not in ("new", "synth-ok")), None)
        cand.messages = editor.messages(prompts.system(st.budget.metric), st.src, source,
                                            st.top, st.base, diagnosis)
        if tool_mode:
            cand.messages[0]['content'] += ('\nUse exactly one submit_edit tool call. Put the edit in its arguments, '
                'not in prose. This supersedes instructions to output a JSON text object or complete design.')
        if mode == "blocks-json":
            cand.messages[0]["content"] += ('\nJSON shape example (use an actual current ID and actual code): '
                '{"hypothesis":"remove a redundant operation", "block_id":"COPY_CURRENT_ID", '
                '"replace":"COMPLETE_NEW_BLOCK_CONTENT"}. Final answer only; do not append revisions or explanations.')
        if repair_contract:
            cand.messages[-1]['content'] += repair_scope.prompt(repair_contract)
        elif getattr(st.cfg,'evidence_guidance',False):
            from . import guidance
            if getattr(st.cfg,'guidance_mode','on') == 'scoped':
                from . import scoped_guidance as guidance
            from .synth import liberty_cells
            cand.guidance=guidance.prepare(source,st.base,st.info,liberty_cells(st.cfg.lib_file),cand,st.candidates)
            cand.messages[-1]['content'] += guidance.prompt(cand.guidance)
        else:
            cand.messages[-1]["content"] += ("\nStrategy preference (within the local-edit constraint): "
                + prompts.STRATEGIES.get(cand.strategy, "one local simplification")
                + "\nBaseline cell inventory: " + prompts.cells_line(getattr(st.base, "cells", {})))
    if getattr(st.cfg,'pipeline_guidance',False):
        from . import pipeline_guidance
        parent=next((c for c in st.candidates if c.id==cand.parent),None)
        source=parent.text if parent is not None and parent.text else st.src
        cand.guidance=pipeline_guidance.prepare(st.cfg,source,st.top)
        cand.messages=list(cand.messages)+[{'role':'user','content':pipeline_guidance.prompt(cand.guidance)}]
    context = feedback_context([c for c in st.candidates if c is not cand], st.base)
    if context and getattr(st.cfg, "structured_feedback", True):
        cand.messages = list(cand.messages) + [{"role": "user", "content": context}]
    try:
        tool = editor.tool(source) if tool_mode else None
        if repair_contract:
            tool['function']['parameters']['properties']['block_id']['enum'] = [repair_contract['block_id']]
        if tool_mode and not editor.tool(source)['function']['parameters']['properties'][
                'statement_id' if mode == 'expressions-tool' else 'block_id']['enum']:
            raise LLMError('no supported edit sites; no API request sent')
        cand.response = st.llm.chat(cand.messages, tag=f"{cand.id}_{cand.strategy or 'x'}",
                                    thinking=thinking, temperature=temperature,
                                    max_tokens=min(st.cfg.llm_max_tokens, 16000 if thinking else 8000),
                                    **({"json_output": True} if mode == "blocks-json" else
                                       {"tool":tool} if tool_mode else {}))
        if local:
            try:
                edited, plan = editor.apply(source, cand.response)
                if repair_contract:
                    repair_scope.validate(source, edited, repair_contract)
                cand.text, cand.plan = edited, plan
                cand.patch = {"mode": mode, "applied": True, "changed": cand.text != source}
            except (ValueError, TypeError) as e:
                cand.patch = {"mode": mode, "applied": False, "error": str(e)}
                cand.status, cand.problem, cand.repairable = "format", f"[local patch] {e}", True
    except LLMError as e:
        cand.status = "llm-error"
        cand.problem = str(e)
        log(f"{cand.id}: LLM error {e}", "llm")
    finally:
        cand.feedback = candidate_feedback(cand, st.base)
        write_json(os.path.join(st.outdir, "candidates", f"{cand.id}.json"), cand.to_dict())


def node_generate(st):
    strategies = _strategies(st)[:st.calls_left()]
    if not strategies:
        return
    cands = []
    for i, s in enumerate(strategies):
        c = st.new_cand(f"init:{s}", strategy=s)
        user = prompts.initial_user(st.src, st.top, st.base, st.info, st.verifier.event_sensitive, s)
        c.messages = [{"role": "system", "content": prompts.system(st.budget.metric)}, {"role": "user", "content": user}]
        c.thinking = st.thinking_for("init", i)
        cands.append(c)
    with ThreadPoolExecutor(min(len(cands), st.cfg.jobs)) as ex:
        list(ex.map(lambda c: _call(st, c, c.thinking, temperature=0.2 + 0.2 * cands.index(c)), cands))
    st.pending = [c for c in cands if c.status != "llm-error"]


def _extract_plan(resp):
    lines = []
    grab = False
    for ln in (resp or "").splitlines():
        if ln.strip().upper().startswith("PLAN"):
            grab = True
            rest = ln.split(":", 1)[1].strip() if ":" in ln else ""
            if rest:
                lines.append(rest)
            continue
        if grab:
            if ln.strip().startswith("```"):
                break
            if ln.strip():
                lines.append(ln.strip())
    return "\n".join(lines[:8])


def _extract_rtl(st, c):
    if c.status == "format" and c.problem.startswith("[local patch]"):
        return
    if c.text is None:
        c.plan = _extract_plan(c.response)
        c.text = extract_verilog(c.response, st.top)
    if c.text is None:
        c.status, c.repairable = "format", True
        c.problem = f"No complete ```verilog block defining module `{st.top}` was found."
        return
    c.rtl_sha256 = hashlib.sha256(c.text.encode()).hexdigest()


def _unique_pending(st, pending):
    """Claim exact RTL in proposal order before workers start synthesis."""
    seen = {hashlib.sha256(st.src.encode()).hexdigest(): "original"}
    for old in st.candidates:
        if old in pending or not old.rtl_sha256 or old.duplicate_of:
            continue
        # Allow retries after a tool failure or incomplete proof.
        if old.status == "synth-error" or getattr(getattr(old.verify, "formal", None), "status", None) in (
                "bounded", "unknown", "skipped", "timeout", "error"):
            continue
        seen.setdefault(old.rtl_sha256, old.id)
    unique = []
    for c in pending:
        _extract_rtl(st, c)
        if c.rtl_sha256 is None:
            continue
        if c.rtl_sha256 in seen:
            c.duplicate_of = seen[c.rtl_sha256]
            c.status, c.repairable = "duplicate", False
            c.problem = f"Identical RTL to {c.duplicate_of}. Try a different structure."
            continue
        seen[c.rtl_sha256] = c.id
        unique.append(c)
    return unique


def _prepare(st, c):
    """Check and synthesize one proposal."""
    if not c.rtl_sha256:
        _extract_rtl(st, c)
        if not c.rtl_sha256:
            return
    issues = sanity_issues(c.text, st.top, st.src)
    if issues:
        c.status, c.repairable = "sanity", True
        c.problem = "[rules] " + "; ".join(issues)
        return
    c.file = os.path.join(st.outdir, "candidates", f"{c.id}.v")
    write_text(c.file, c.text)
    # a candidate that synthesizes far slower than the original (e.g. an exploding unrolled loop)
    # is abandoned early instead of blocking the round for the global 600 s limit
    limit = max(60, int(8 * (st.base.seconds or 0)))
    c.synth = evaluate(st.cfg, [c.file], st.top, st.budget.metric, timeout=limit)
    if not c.synth.ok and "[TIMEOUT]" in (c.synth.error or ""):
        c.synth.error = f"synthesis exceeded {limit}s (original needs {st.base.seconds:.0f}s); avoid constructs that unroll into huge logic"
    if not c.synth.ok:
        c.status, c.repairable = "synth-error", True
        c.problem = f"[yosys] {c.synth.error}"
        return
    new_cells = set(getattr(c.synth, "unmapped", [])) - set(getattr(st.base, "unmapped", []))
    if new_cells:
        # their area would be missing from the metric: never a legitimate saving
        c.status, c.repairable = "synth-error", True
        c.problem = (f"[yosys] your design needs cells the library cannot map ({', '.join(sorted(new_cells))}); "
                     "use ordinary edge-triggered registers like the original")
        return
    a = c.synth.area
    n_mem = sum(n for t, n in c.synth.cells.items() if t.startswith("$mem"))
    n_mem0 = sum(n for t, n in st.base.cells.items() if t.startswith("$mem"))
    if n_mem > n_mem0 and not st.budget.allow_mem:
        # the scoring script does not map memories, so their decode/mux logic would vanish from
        # the area report without any real saving -> not a legitimate gain
        c.status, c.repairable = "mem-artifact", True
        c.problem = ("[rules] your coding style makes Yosys infer a memory array ($mem cells); the scoring "
                     "flow does not map memories, which hides their logic instead of reducing it. Implement "
                     "storage as registers like the original (constant-index or reset-loop style).")
        return
    from .autonomous import POLICIES
    if (c.origin.startswith(("arithmetic:decode_", "arithmetic:logic_"))
            or getattr(st.cfg, "decision_policy", "") in POLICIES):
        from .synth import robust_gain
        if (not getattr(c.synth, "alt", None) or not getattr(st.base, "alt", None)
                or not robust_gain(c.synth, st.base)):
            c.status = "no-gain"
            c.problem = "[metrics] requires gain and non-increasing depth on both flows"
            return
    if area_gain(c.synth, st.base) and not timing_kept(c.synth, st.base):
        c.status, c.repairable = "timing-worse", True
        c.problem = (f"[metrics] {c.synth.describe()}: the area is good but the timing is worse than the "
                     f"baseline ({st.base.describe()}). Critical path: "
                     f"{' -> '.join(c.synth.ltp_path) or '?'}. Shorten that path (fewer, faster cells "
                     f"between registers/ports, less fanout on it).")
        return
    if not gain_ok(c.synth, st.base):
        c.status = "no-gain"
        c.problem = f"[metrics] {c.synth.describe()} is not better than the baseline {st.base.describe()}"
        return
    if st.course_guarded():
        c.course = course_eval(st.cfg, [c.file], st.top, timeout=limit)
        why = st.course_problem(c.course)
        if why:
            c.status, c.repairable = "course-worse", True
            c.problem = (f"[metrics] flattened area {a:.1f} is better, but the course script does not flatten "
                         f"and then reads {why}. Keep the original module hierarchy (every submodule with "
                         f"its name, ports and instance) and optimize inside the modules.")
            return
    c.status = "synth-ok"


def node_evaluate(st):
    pend = st.pending
    st.pending = []
    if not pend:
        return
    unique = _unique_pending(st, pend)
    generated = [c for c in pend if c.strategy not in ("resynth", "arithmetic")]
    if generated:
        st.duplicate_rounds = st.duplicate_rounds + 1 if all(c.duplicate_of for c in generated) else 0
    if unique:
        with ThreadPoolExecutor(min(len(unique), st.cfg.jobs)) as ex:
            list(ex.map(lambda c: _prepare(st, c), unique))
    thr = st.best_key()
    best_area = st.best.synth.area if st.best else st.base.area
    to_verify = [c for c in pend
                 if (c.status == "synth-ok" and c.key(st.base) < thr)
                 or (c.status == "timing-worse" and c.synth.area < best_area
                     and (c.strategy != "arithmetic" or st.budget.resynth != "off"))]
    # Matching timing and cell counts do not establish functional identity.
    # Only exact RTL repeats have been removed, before synthesis.
    for c in pend:
        if c.status in ("synth-ok", "timing-worse") and c not in to_verify:
            c.status = "not-better"
            c.repairable = False
    with ThreadPoolExecutor(max(1, min(len(to_verify), st.cfg.jobs))) as ex:
        list(ex.map(lambda c: _verify(st, c), to_verify))
    for c in sorted(to_verify, key=lambda c: c.key(st.base)):
        if c.status == "verified" and c.key(st.base) < st.best_key():
            st.best = c
            log(f"new best {c.id} ({c.origin}): {c.synth.describe()} "
                f"(area {100 * (c.synth.area / st.base.area - 1):+.1f}%, "
                f"delay {100 * (c.synth.delay / max(st.base.delay, 1e-9) - 1):+.1f}%)", "eval")
    for c in pend:
        st.history.append(c.summary())
        c.feedback = candidate_feedback(c, st.base)
        write_json(os.path.join(st.outdir, "candidates", f"{c.id}.json"), c.to_dict())
        if c.status not in ("verified",):
            log(f"{c.id} ({c.origin}): {c.status} {c.problem[:160]!r}", "eval")


def _check_candidate(verifier, c, label):
    if c.origin.startswith('arithmetic:precompute_') and c.guidance:
        return verifier.verify([c.file], label, sum_relations=c.guidance['sum_relations'])
    return verifier.verify([c.file], label)


def _verify(st, c):
    r = _check_candidate(st.verifier, c, c.id)
    c.verify = r
    if r.relaxed and c.status != "timing-worse":
        # usable only as a fallback (identical after reset; differs in power-up X / glitch events)
        c.status = "relaxed"
        c.repairable = c.strategy not in ("resynth", "arithmetic")
        c.problem = prompts.describe_failure(r, st.info)
        return
    if r.ok:
        if c.status == "timing-worse":
            c.problem = ("[metrics] the design is functionally correct (verified) and its area is good "
                         f"({c.synth.describe()}), but the timing is worse than the baseline "
                         f"({st.base.describe()}). Keep the logic but shorten the critical path "
                         f"{' -> '.join(c.synth.ltp_path) or ''} (fewer/faster cells between registers).")
            return
        c.status = "verified"
    else:
        c.status = f"fail-{r.stage}"
        # a netlist from ABC has no conversation to continue: never send it to the LLM for repair
        c.repairable = c.strategy not in ("resynth", "arithmetic")
        c.problem = prompts.describe_failure(r, st.info)


def _repairable(st):
    thr = st.best_key()
    out = []
    for c in st.candidates:
        if (getattr(st.cfg, "rewrite_mode", "whole") in ("local", "blocks", "blocks-json", "blocks-tool", "expressions-tool", "comb-tool") and c.verify is not None
                and c.verify.formal is not None
                and c.verify.formal.status in ("bounded", "unknown", "skipped", "error", "timeout")):
            # Lack of a proof is not a repairable counterexample. Try a different local
            # hypothesis through normal refinement instead of asking to "fix" unknown behavior.
            continue
        if (not c.repairable or c.strategy in ("resynth", "arithmetic") or c.depth >= st.budget.max_repair
                or getattr(c, "repaired", False)):
            continue
        if c.synth and c.synth.ok and c.status not in ("timing-worse",) and c.key(st.base) >= thr:
            continue
        out.append(c)
    return out


def _pending_resynth_sources(st):
    mode = st.budget.resynth
    if st.error or mode in (None, False, "off"):
        return []
    srcs = []
    if "orig" not in st.resynth_sources and not (mode == "fallback" and st.best is not None):
        srcs.append(("orig", [st.rtl_file]))
    if (mode == "full" and st.best is not None and st.best.strategy != "resynth"
            and st.best.id not in st.resynth_sources):
        srcs.append((st.best.id, [st.best.file]))
    # a verified LLM design that is smaller but too deep: depth-oriented re-synthesis may rescue it
    best_area = st.best.synth.area if st.best else st.base.area
    deep = sorted([c for c in st.candidates if c.status == "timing-worse" and c.verify is not None and c.verify.ok
                   and c.synth.area < best_area and c.strategy != "resynth"
                   and c.id not in st.resynth_sources], key=lambda c: c.synth.area)
    if deep and mode != "off":
        srcs.append((deep[0].id, [deep[0].file]))
    # a smaller LLM design that only failed strict waveforms (e.g. its own zero-width glitches): the
    # single-evaluation netlist form removes self-inflicted glitches and often makes it strict
    relaxed = sorted([c for c in st.candidates if c.status == "relaxed" and c.strategy != "resynth"
                      and c.synth is not None and c.synth.area < best_area
                      and c.id not in st.resynth_sources], key=lambda c: c.synth.area)
    if relaxed and mode != "off":
        srcs.append((relaxed[0].id, [relaxed[0].file]))
    return srcs


def _end_phase(st):
    if _pending_resynth_sources(st):
        return "resynth"
    return route_after_resynth(st)


def route_after_evaluate(st):
    if st.error:
        return "finalize"
    if st.duplicate_rounds >= 2:
        st.stop_reason = "two consecutive rounds returned only identical RTL"
        return _end_phase(st)
    if not st.budget_left():
        st.stop_reason = st.stop_reason or "budget exhausted"
        return _end_phase(st)
    if _repairable(st):
        return "repair"
    if st.refine_rounds < st.budget.max_refine and st.no_gain_rounds < st.budget.patience:
        return "refine"
    st.stop_reason = st.stop_reason or ("no further gain" if st.no_gain_rounds else "refine rounds done")
    return _end_phase(st)


def node_resynth(st):
    """Zero-token ABC re-synthesis of the original and of the current best candidate."""
    from .resynth import resynth, DEFAULT_SET, LEGACY_SET
    portfolio = DEFAULT_SET if st.budget.metric == "full" else LEGACY_SET
    st.resynth_done = True
    sources = _pending_resynth_sources(st)
    st.resynth_sources.update(sid for sid, _f in sources)
    arithmetic_ids = {c.id for c in st.candidates if c.strategy == "arithmetic"}
    # Carry structures need depth-preserving rewriting. Deep area search tended
    # to undo their fast carry network; keep the full portfolio for other RTL.
    jobs = [(sid, files, s, False) for sid, files in sources
            for s in (("dc2x3", "syn2_dch") if sid in arithmetic_ids else portfolio)]
    # Hierarchical original under the demo metric: also re-synthesize the top alone and keep its
    # submodules, so the unflattened run_demo reading improves too.  (The full metric evaluates the
    # flattened design, so flattened netlists are directly comparable there.)
    if st.course_guarded() and st.info.submodules and any(sid == "orig" for sid, _f in sources):
        jobs += [("orig", [st.rtl_file], s, True) for s in portfolio]
    if not jobs:
        return

    def work(job):
        sid, files, script, hier = job
        tag = ("h_" if hier else "") + script
        text, msg = resynth(st.cfg, files, st.top, os.path.join(st.workdir, "resynth", f"{sid}_{tag}"),
                            script=script, seconds=st.budget.resynth_seconds, orig_src=st.src, hier=hier,
                            x_safe=st.info.is_sequential)
        return sid, tag, text, msg
    # Independent ABC processes share the configured concurrency ceiling.
    with ThreadPoolExecutor(min(len(jobs), st.cfg.jobs)) as ex:
        results = list(ex.map(work, jobs))
    seen = set()
    for sid, script, text, msg in results:
        if not text or text in seen:
            continue
        seen.add(text)
        c = st.new_cand(f"resynth:{script}({sid})", parent=None if sid == "orig" else sid, strategy="resynth")
        c.text = text
        c.plan = f"ABC logic re-synthesis ({script}) of {'the original RTL' if sid == 'orig' else sid}"
        st.pending.append(c)


def route_after_resynth(st):
    if st.duplicate_rounds >= 2:
        return "finalize"
    if (st.best is None and not st.rescue_done and st.budget.rescue_calls > 0 and st.llm.available()
            and not st.error and st.elapsed() < st.budget.time_limit
            and (st.budget.call_limit is None or st.usage.logical_calls < st.budget.call_limit)):
        # Zero-width re-dumps can block strict waveform matching after restructuring.
        # Avoid further rescue calls once this search has found only a relaxed comb gain.
        relaxed_gain = any(c.status == "relaxed" and _gainful(st, c) for c in st.candidates)
        if (st.budget.allow_relaxed and relaxed_gain and not st.info.is_sequential
                and st.verifier.event_sensitive):
            st.stop_reason = st.stop_reason or "relaxed gain; original has glitch events (rescue skipped)"
            return "finalize"
        return "rescue"
    return "finalize"


def node_rescue(st):
    """Nothing verified gave a gain yet: spend a few more LLM calls on structural strategies."""
    st.rescue_done = True
    st.budget.max_calls = st.usage.logical_calls + st.budget.rescue_calls
    st.budget.max_refine = st.refine_rounds + 1
    st.no_gain_rounds = 0
    used = {c.strategy for c in st.candidates}
    pool = prompts.RESCUE_SEQ if st.info.is_sequential else prompts.RESCUE_COMB
    picks = ([s for s in pool if s not in used][:2] or pool[:2])[:st.calls_left()]
    if not picks:
        return
    cands = []
    for i, s in enumerate(picks):
        c = st.new_cand(f"rescue:{s}", strategy=s)
        user = prompts.initial_user(st.src, st.top, st.base, st.info, st.verifier.event_sensitive, s,
                                    history=st.history)
        c.messages = [{"role": "system", "content": prompts.system(st.budget.metric)}, {"role": "user", "content": user}]
        cands.append(c)
    log(f"rescue round with strategies {picks}", "rescue")
    with ThreadPoolExecutor(min(len(cands), st.cfg.jobs)) as ex:
        list(ex.map(lambda c: _call(st, c, st.thinking_for("rescue"), temperature=0.5), cands))
    st.pending = [c for c in cands if c.status != "llm-error"]


def node_repair(st):
    todo = _repairable(st)[:min(2, st.calls_left())]
    if not todo:
        return
    news = []
    for c in todo:
        c.repaired = True
        n = st.new_cand(f"repair({c.id})", parent=c.id, depth=c.depth + 1, strategy=c.strategy)
        n.messages = list(c.messages) + [{"role": "assistant", "content": c.response},
                                         {"role": "user", "content": prompts.repair_user(c.problem)}]
        news.append(n)
    with ThreadPoolExecutor(min(len(news), getattr(st.cfg, "jobs", len(news)))) as ex:
        list(ex.map(lambda n: _call(st, n, thinking=st.thinking_for("repair"), temperature=0.3), news))
    st.pending = [n for n in news if n.status != "llm-error"]


def node_refine(st):
    st.refine_rounds += 1
    before = st.best_key()
    if st.best is None:
        # nothing verified yet: try a different strategy from scratch
        used = {c.strategy for c in st.candidates}
        allowed = [s for s in prompts.STRATEGIES if st.info.is_sequential or s != "sequential"]
        rest = [s for s in allowed if s not in used] or ["minimal"]
        c = st.new_cand(f"init:{rest[0]}", strategy=rest[0])
        user = prompts.initial_user(st.src, st.top, st.base, st.info, st.verifier.event_sensitive, rest[0])
        c.messages = [{"role": "system", "content": prompts.system(st.budget.metric)}, {"role": "user", "content": user}]
        _call(st, c, thinking=st.thinking_for("rescue"))
    else:
        c = st.new_cand(f"refine#{st.refine_rounds}({st.best.id})", parent=st.best.id, strategy="refine")
        user = prompts.refine_user(st.best.text, st.top, st.base, st.best.synth, st.history, st.info,
                                   st.verifier.event_sensitive)
        c.messages = [{"role": "system", "content": prompts.system(st.budget.metric)}, {"role": "user", "content": user}]
        _call(st, c, thinking=False, temperature=0.4)
    st.pending = [c] if c.status != "llm-error" else []
    st.round_best_before = before


def node_evaluate_refine(st):
    node_evaluate(st)
    before = st.round_best_before if st.round_best_before is not None else st.best_key()
    after = st.best_key()
    gain = 1.0 if after[:2] < before[:2] else before[-1] - after[-1]
    if gain < st.budget.min_gain * (W_AREA + W_DELAY):
        st.no_gain_rounds += 1
    else:
        st.no_gain_rounds = 0


def _gainful(st, c):
    return c.synth is not None and gain_ok(c.synth, st.base)


def node_finalize(st):
    from .report import write_reports
    strict = sorted([c for c in st.candidates if c.status == "verified" and _gainful(st, c)],
                    key=lambda c: c.key(st.base))
    relaxed = sorted([c for c in st.candidates if c.status == "relaxed" and _gainful(st, c)],
                     key=lambda c: c.key(st.base)) if st.budget.allow_relaxed else []
    chosen = None
    st.final_tier = None
    if st.verifier is not None and (strict or relaxed):
        deep = Verifier(st.cfg, st.info, [st.rtl_file], os.path.join(st.workdir, "final"), budget="high",
                        formal_timeout=240, accept=st.budget.accept, course_tbs=st.course_tbs,
                        unknown_inputs=_check_unknown_inputs(st))
        ok, err = deep.prepare()
        if not ok:
            st.error = f"final reference simulation failed: {err}"
            st.stop_reason = "final verification unavailable; original RTL retained"
        # strict candidates first; relaxed ones only if no strict candidate has a gain
        for tier, pool in ((("strict", strict), ("relaxed", relaxed)) if ok else ()):
            for c in pool[:4]:
                r = _check_candidate(deep, c, f"final_{c.id}")
                good = r.ok or (tier == "relaxed" and r.relaxed)
                if good:
                    chosen = c
                    st.final_tier = "strict" if r.ok else "relaxed"
                    st.final_verify = r
                    break
                c.status = f"fail-final-{r.stage}"
                c.problem = prompts.describe_failure(r, st.info)
                c.verify = r
                c.feedback = candidate_feedback(c, st.base)
                write_json(os.path.join(st.outdir, "candidates", f"{c.id}.json"), c.to_dict())
                log(f"{c.id} rejected by deep verification: {c.problem[:200]}", "final")
            if chosen is not None:
                break
    if chosen is not None and st.final_tier == "relaxed":
        log(f"using RELAXED candidate {chosen.id}: identical after reset, differs only in power-up X or "
            f"zero-width waveform events", "final")
    st.final = chosen
    if chosen is not None:
        st.final_course = chosen.course or course_eval(st.cfg, [chosen.file], st.top)
    if not st.stop_reason:
        st.stop_reason = "verified improvement" if chosen else "no verified gain"
    out_v = os.path.join(st.outdir, "optimized.v")
    write_text(out_v, chosen.text if chosen else st.src)
    write_reports(st)
    if not st.keep_work:
        shutil.rmtree(st.workdir, ignore_errors=True)


def build_graph():
    from . import autonomous, decision, transfer_search
    g = StateGraph("rtl-opt")
    g.add_node("autonomous", lambda st: autonomous.run(st, node_arithmetic, node_evaluate))
    g.add_edge("autonomous", "finalize")
    g.add_node("decision", lambda st: decision.run(st, node_evaluate))
    g.add_edge("decision", "finalize")
    g.add_node("setup", node_setup)
    g.add_node("arithmetic", node_arithmetic)
    g.add_node("evaluate_arithmetic", node_evaluate)
    g.add_node("transfer_search", lambda st: transfer_search.run(st, node_evaluate))
    g.add_node("generate", node_generate)
    g.add_node("evaluate", node_evaluate)
    g.add_node("repair", node_repair)
    g.add_node("refine", node_refine)
    g.add_node("evaluate_refine", node_evaluate_refine)
    g.add_node("resynth", node_resynth)
    g.add_node("evaluate_resynth", node_evaluate)
    g.add_node("finalize", node_finalize)
    g.add_node("rescue", node_rescue)
    g.add_edge("resynth", "evaluate_resynth")
    g.add_conditional_edges("evaluate_resynth", route_after_resynth)
    g.add_edge("rescue", "evaluate")
    after_arithmetic = lambda s: "generate" if s.budget_left() else _end_phase(s)
    def after_setup(s):
        if s.error:
            return "finalize"
        if getattr(s.cfg, "decision_policy", "default") in autonomous.POLICIES:
            return "autonomous"
        if getattr(s.cfg, "decision_policy", "default") != "default":
            return "decision"
        return "arithmetic" if s.budget.arithmetic else after_arithmetic(s)
    g.add_conditional_edges("setup", after_setup)
    g.add_edge("arithmetic", "evaluate_arithmetic")
    def after_first_pass(s):
        if (getattr(s.cfg, "transfer_search", "base") in ("first", "single", "frontier")
                and s.budget.metric == "full" and s.budget.accept == "proved"
                and not s.budget.allow_relaxed and (s.budget.max_calls == 0 or s.budget.call_limit == 0)):
            return "transfer_search"
        return after_arithmetic(s)
    g.add_conditional_edges("evaluate_arithmetic", after_first_pass)
    g.add_conditional_edges("transfer_search", after_arithmetic)
    g.add_edge("generate", "evaluate")
    g.add_conditional_edges("evaluate", route_after_evaluate)
    g.add_edge("repair", "evaluate")
    g.add_edge("refine", "evaluate_refine")
    g.add_conditional_edges("evaluate_refine", route_after_evaluate)
    g.add_edge("finalize", END)
    return g


def optimize(cfg, rtl_file, outdir, top=None, budget=None, workdir=None, keep_work=False, course_tbs=()):
    from .verilog_utils import detect_top
    src = read_text(rtl_file)
    top = top or detect_top(src)
    st = OptState(cfg, rtl_file, top, outdir, budget or Budget(), workdir, keep_work)
    st.course_tbs = [os.path.abspath(p) for p in course_tbs]
    g = build_graph()
    st.trace = g.run(st, "setup")
    return st
