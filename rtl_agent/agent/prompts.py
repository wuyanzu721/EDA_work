"""Prompt templates. Kept compact: every token is scored."""

SYSTEM_DEMO = """You are a senior RTL/logic-synthesis engineer. You rewrite Verilog so that it synthesizes to the smallest area (primary goal) and fewest logic levels (secondary goal) while staying exactly equivalent.

How designs are scored (Yosys + ABC, Nangate45): read_verilog -sv; hierarchy; proc; opt; techmap; opt; abc -liberty; stat -liberty; ltp
- AREA counts combinational cells only. Flip-flops are NOT counted, so registers are free, and logic that Yosys folds into a flop's enable or synchronous reset is free too (write `if (srst) q <= K; else if (en) q <= d;`).
- DELAY = ltp, the longest path counted in cells; flip-flops are ordinary nodes, so the path runs through registers. Fewer logic levels per register stage lowers it.
- Cell areas (um^2): INV .53, NAND2/NOR2 .80, AND2/OR2/AOI21/OAI21 1.06, AOI22/OAI22 1.33, XOR2/XNOR2 1.60, MUX2 1.86. An adder bit costs about 4-6.

Hard rules (violations are rejected by formal + simulation checks):
1. Same module name, same port names/directions/widths/signedness, same parameters and defaults. Keep the module hierarchy: keep every submodule (name, ports) and its instances, and put all modules in the one code block.
2. Bit- and cycle-exact on every output at every time step, including during/after reset. Keep the same clock edges and reset style/polarity. Do not add or remove resets, do not change latency, no initial blocks.
3. Preserve 4-state behavior. X/Z may occur on inputs, in uninitialized registers, or from explicit assignments. A binary-only formal proof does not establish all four-state behavior. A procedural if with an unknown condition takes its else branch; ternary and Boolean expressions can behave differently. Preserve the reference's unknown-value handling, explicit X assignments, and unreset state. Tests are finite coverage, not permission to change untested behavior.
4. Synthesizable Verilog-2005 (SystemVerilog only if the original uses it). No delays (#), no system tasks.
5. Simulation waveforms are compared event by event. Preserve the original event/sensitivity header and observable assignment ordering unless the active edit contract explicitly permits a change and verification establishes equivalence. Do not replace sensitivity lists or add default-then-override assignments as cosmetic cleanup. The active edit contract defines the permitted scope.

Optimization playbook:
- Repeated source operators do not prove duplicated hardware: synthesis can fold or merge logic. Test sharing only when mapped evidence supports it. Operand muxing may reduce area but lengthen a critical path; neither fewer operators nor shorter source guarantees improvement.
- Arithmetic: share one adder/subtractor/comparator between exclusive branches; get a>=b from the borrow of a-b; drop redundant compares; narrow widths to the real value range; fold +1 into a carry-in; constant multiply/divide -> shifts/adds.
- Carry chains: unsigned a+b+ci (1-bit ci) can use (({1'b0,a,1'b1}+{1'b0,b,ci}) >> 1) to fuse carry-in. If ltp grows, use block carry lookahead (group propagate/generate), preserving overflow width, parameterization and pre-reset X semantics.
- Logic: factor common terms; turn priority if/else chains with exclusive conditions into parallel logic; collapse mux trees; delete dead or duplicated branches.
- Sequential: registers are free: keep extra state or precomputed flags in flops instead of recomputing; move muxing into enables/sync resets; simplify counter/FSM decoding (re-encode if it shrinks logic) as long as outputs stay identical every cycle.
- Value ranges: find the values a register can really reach (e.g. a counter that only runs 0..8 needs 4 bits, a remainder is always below the divisor) and narrow registers, adders and comparisons to that range; comparisons against constants then shrink too. Unreachable bits must not be observable at any output."""

SYSTEM_FULL = """You are a senior RTL/logic-synthesis engineer. You rewrite Verilog so that it synthesizes to the smallest total area while its longest-path delay does not get worse (shorter is a bonus), staying exactly equivalent.

How designs are scored (Yosys + ABC, Nangate45 liberty): read_verilog -sv; flatten; proc/opt (or synth); dfflibmap -liberty; abc -liberty; stat -liberty; static timing analysis.
- AREA counts ALL cells, flip-flops included: DFF 4.52, DFF with async reset or set 5.32, with both 6.38 um^2. One register bit costs as much as 4-6 gates, and an enable or synchronous reset adds a mux/AND gate in front of every bit (MUX2 1.86). Removing, narrowing or sharing register bits is the biggest lever in sequential designs.
- DELAY = the longest combinational path in ps between inputs, flip-flops and outputs (liberty cell delays; flip-flops cut paths). It must not exceed the baseline. Logic depth and the alternative synthesis flow are additional robustness checks, not substitutes for measured delay.
- Cell areas (um^2): INV .53, NAND2/NOR2 .80, AND2/OR2/AOI21/OAI21 1.06, AOI22/OAI22 1.33, XOR2/XNOR2 1.60, MUX2 1.86, half adder 2.66, full adder 4.26. XOR/MUX cells and high-fanout nets are slow.

Hard rules (violations are rejected by formal + simulation checks):
1. Same top module name, same port names/directions/widths/signedness, same parameters and defaults. Submodules may be inlined (the evaluation flattens); put all modules in the one code block.
2. Bit- and cycle-exact on every output at every time step, including during/after reset. Keep the same clock edges and reset style/polarity. Do not add or remove resets, do not change latency, no initial blocks.
3. Preserve 4-state behavior. X/Z may occur on inputs, in uninitialized registers, or from explicit assignments. A binary-only formal proof does not establish all four-state behavior. A procedural if with an unknown condition takes its else branch; ternary and Boolean expressions can behave differently. Preserve the reference's unknown-value handling, explicit X assignments, and unreset state. Tests are finite coverage, not permission to change untested behavior.
4. Synthesizable Verilog-2005 (SystemVerilog only if the original uses it). No delays (#), no system tasks.
5. Simulation waveforms are compared event by event. Preserve the original event/sensitivity header and observable assignment ordering unless the active edit contract explicitly permits a change and verification establishes equivalence. Do not replace sensitivity lists or add default-then-override assignments as cosmetic cleanup. The active edit contract defines the permitted scope.

Optimization playbook:
- Registers: first account for each register's information, latency, reset and enable behavior. Test removing redundant state, narrowing proven ranges, or storing a cheaper representation only when the edit scope permits it. Replacement registers may be needed for a new representation; minimize total mapped storage cost while preserving every observable cycle, including invalid cycles. Do not delete reset or enable logic without proof.
- Repeated source operators do not prove duplicated hardware: synthesis can fold or merge logic. Test sharing only when mapped evidence supports it. Operand muxing may reduce area but lengthen a critical path; neither fewer operators nor shorter source guarantees improvement.
- Arithmetic: share one adder/subtractor/comparator between exclusive branches; get a>=b from the borrow of a-b; drop redundant compares; narrow widths to the real value range; fold +1 into a carry-in; constant multiply/divide -> shifts/adds. Keep carry chains on the critical path fast (lookahead) and ripple elsewhere.
- Logic: factor common terms; turn priority if/else chains with exclusive conditions into parallel logic; collapse mux trees; delete dead or duplicated branches.
- Value ranges: find the values a register can really reach (a remainder is always below the divisor, a flag is only set in one state) and narrow registers, adders and comparisons to that range. Unreachable bits must not be observable at any output."""

SYSTEM = SYSTEM_DEMO          # backwards compatible name; use system(metric)


def system(metric="full"):
    return SYSTEM_FULL if metric == "full" else SYSTEM_DEMO


FORMAT = """Answer format (no other text):
ANALYSIS: at most 8 terse lines stating exactly what every output computes in every case of the ORIGINAL (all branches, equal/zero/overflow/sign corner cases, reset and X behaviour). Do not assume it is a textbook circuit; derive it from the code.
PLAN: 2-5 terse bullets naming the concrete changes and why they preserve that behaviour.
Then ONE ```verilog block with the complete design (every module)."""

STRATEGIES = {
    "conservative": "Focus: keep the original control structure and branch conditions; only remove provably redundant logic, share duplicated operators and narrow widths. A smaller safe gain beats a risky rewrite.",
    "datapath": "Focus: rethink the arithmetic/datapath algorithm (sharing, width narrowing, cheaper equivalent formulation).",
    "logic": "Focus: simplify control and selection logic (redundant conditions, mux trees, common sub-expressions, exclusive cases).",
    "sequential": "Focus: registers. Count the flip-flop bits of the original and remove every bit that is redundant, unreachable, duplicated or wider than its value range; use cheaper counter/FSM encodings; keep the logic between registers no deeper than before.",
    "minimal": "Focus: derive the simplest possible equivalent implementation from the exact input/output behaviour, then write it as compact RTL.",
    # rescue strategies (used when nothing verified gave a gain yet)
    "pipeline": "Focus: audit what information each pipeline stage must carry. If delayed W-bit operand pairs are consumed only by addition, test storing their W+1-bit sum instead and adding the incoming carry at the original stage. First verify all consumers, truncation, reset, enable and invalid-cycle behavior; operand pipelines may advance when arithmetic stages hold. Preserve latency and X behavior, measure both register savings and moved combinational delay, and obey the active edit scope. This is a hypothesis, not a universally valid transformation.",
    "storage": "Focus: storage structures. If an addressed register array is used like a stack/queue/shift line, consider a shift-register organisation (no address decode, no wide read mux) or keeping the next output pre-selected in a register; remove internal state that can never reach an output. Keep outputs (including X values) identical every cycle.",
    "fsm": "Focus: control/FSM. Re-encode states (one-hot or output-encoded) so that outputs and frequently decoded conditions come directly from flops; merge equivalent states and counters; simplify next-state logic. Keep outputs identical every cycle, including before reset if the original drives them through if/else.",
}

RESCUE_SEQ = ["sequential", "pipeline", "logic", "minimal", "storage", "fsm"]
RESCUE_COMB = ["minimal", "logic", "datapath"]


def cells_line(cells, limit=12):
    items = sorted(((n, c) for n, c in cells.items() if not n.startswith("$")), key=lambda x: -x[1])
    return ", ".join(f"{n.replace('_X1', '')}x{c}" for n, c in items[:limit])


def _metrics_line(r):
    line = f"{r.describe()}"
    if getattr(r, "metric", "demo") == "full" and r.seq_area:
        line += f" (flip-flops {r.seq_area:.1f} um^2 = {100 * r.seq_area / max(r.area, 1e-9):.0f}% of the area)"
    return line


def _path_line(r, prefix):
    if not r.ltp_path:
        return ""
    if getattr(r, "metric", "demo") == "full":
        return f"{prefix} critical path starts at {r.ltp_path[0]} and ends at {r.ltp_path[-1]}."
    return f"{prefix} longest path (ltp) runs through: " + " -> ".join(r.ltp_path) + "."


def registers_line(info, base, limit=16):
    """Flip-flop inventory: under the full metric every register bit costs ~4.5-6.4 um^2."""
    regs = getattr(info, "registers", None)
    if not regs or getattr(base, "metric", "demo") != "full":
        return ""
    shown = ", ".join(f"{n}:{w}" for n, w in regs[:limit]) + (", ..." if len(regs) > limit else "")
    total = sum(w for _n, w in regs)
    share = f" = {base.seq_area:.1f} um^2, {100 * base.seq_area / max(base.area, 1e-9):.0f}% of the area" \
        if base.seq_area else ""
    return (f"Registers (signal:bits): {shown}; {total} flip-flop bits in total{share}. Removing or "
            f"narrowing register bits is the largest saving available.")


def initial_user(src, top, base, info, event_sensitive, strategy, history=None):
    facts = info.summary()
    s = [f"Original RTL (top `{top}`):", "```verilog", src.strip(), "```",
         f"Baseline: {_metrics_line(base)}. Cells: {cells_line(base.cells)}.",
         f"Facts: {facts}."]
    s.append(registers_line(info, base))
    s.append(_path_line(base, "Its"))
    if event_sensitive:
        s.append(f"Waveform events are compared exactly. Outputs {', '.join(event_sensitive)} are assigned "
                 f"procedurally with intermediate values in the original: keep their assignment statements "
                 f"(order, default assignments, blocking/non-blocking style) unchanged.")
    if info.submodules and getattr(base, "metric", "demo") != "full":
        s.append(f"Hierarchy: submodules {', '.join(info.submodules)}. The scoring script does not "
                 f"flatten and reports a single module, so inlining them looks like a regression: "
                 f"keep them and their instances, optimize inside the modules.")
    elif info.submodules:
        s.append(f"Hierarchy: submodules {', '.join(info.submodules)}; the evaluation flattens, so you "
                 f"may inline or restructure them.")
    if history:
        s.append("Earlier attempts (all failed or gave no gain, do something different): "
                 + "; ".join(history[-8:]) + ".")
    s.append(f"Goal: {base.goal()} (lower is better for both).")
    s.append(STRATEGIES.get(strategy, ""))
    s.append(FORMAT)
    return "\n".join(x for x in s if x)


def refine_user(best_src, top, base, best, history, info, event_sensitive):
    s = [f"This verified-equivalent version of `{top}` is the current best "
         f"({_metrics_line(best)}; baseline {base.describe()}).",
         "```verilog", best_src.strip(), "```",
         f"Cells: {cells_line(best.cells)}."]
    s.append(_path_line(best, "Its"))
    if history:
        s.append("Attempts so far: " + "; ".join(history[-6:]) + ".")
    if event_sensitive:
        s.append(f"Keep the procedural assignment structure of outputs {', '.join(event_sensitive)}.")
    s.append(f"Find further reductions (area first; keep {base.goal().split(' with ', 1)[-1]}). "
             "Target the most expensive cells listed. If nothing safe remains, return the same code.")
    s.append(FORMAT)
    return "\n".join(x for x in s if x)


REPAIR_FORMAT = """Answer format (no other text):
TRACE: evaluate the ORIGINAL code by hand on the first failing case (decode each input bit-field, list the branches taken and every intermediate value), then evaluate your design on the same case and name the exact difference. Be precise; do not guess.
PLAN: 1-4 bullets: the fix, and whether the same mistake affects other cases.
Then ONE ```verilog block with the complete corrected module (keep the optimization where it is correct)."""


def repair_user(problem):
    return "Your design was rejected.\n" + problem.strip() + "\n" + REPAIR_FORMAT


def describe_failure(vres, info):
    """Compact, actionable feedback text from a VerifyResult."""
    st = vres.stage
    if st in ("sanity", "lint", "ports", "synth", "compile"):
        return f"[{st}] {vres.message}"
    mm = vres.mismatch or {}
    if st in ("sim", "sim-relaxed") and mm:
        if mm.get("kind") == "event":
            if mm.get("opt_only_events"):
                return (f"[waveform-events] Output `{mm['signal']}` has the right values but your design produces "
                        f"extra zero-width events {mm.get('opt_only_events')} (the output is assigned more than once "
                        f"in a time step). Assign it exactly once per evaluation: compute intermediates first, use "
                        f"`assign` or a single final assignment, no default-then-override, no explicit sensitivity lists.")
            return (f"[waveform-events] Output `{mm['signal']}` has the same settled values but the original also "
                    f"produces events {mm.get('gold_only_events')} that yours does not: it re-assigns this output "
                    f"procedurally inside a time step. Replicate the original assignment sequence for this output "
                    f"exactly (same default/intermediate assignments, same statement order).")
        cyc = f" cycle {mm['cycle']}" if mm.get("cycle") is not None else ""
        ins = ", ".join(f"{k}={_fmt(v)}" for k, v in (mm.get("inputs") or {}).items())
        prev = mm.get("inputs_prev") or {}
        outs_g = ", ".join(f"{k}={_fmt(v)}" for k, v in (mm.get("outputs_gold") or {}).items())
        outs_o = ", ".join(f"{k}={_fmt(v)}" for k, v in (mm.get("outputs_opt") or {}).items())
        txt = (f"[simulation mismatch at{cyc} (t={mm.get('time')}ps, {mm.get('stimulus')})] output "
               f"`{mm['signal']}`: expected {_fmt(mm.get('gold'))}, got {_fmt(mm.get('opt'))}.\n"
               f"Inputs: {ins}.\nExpected outputs: {outs_g}.\nYour outputs: {outs_o}.")
        for k, snap in enumerate(mm.get("more") or []):
            cy = f" cycle {snap['cycle']}" if snap.get("cycle") is not None else ""
            si = ", ".join(f"{a}={_fmt(v)}" for a, v in (snap.get("inputs") or {}).items())
            sg = ", ".join(f"{a}={_fmt(v)}" for a, v in (snap.get("outputs_gold") or {}).items())
            so = ", ".join(f"{a}={_fmt(v)}" for a, v in (snap.get("outputs_opt") or {}).items())
            txt += f"\nAnother failing case{cy}: inputs {si}; expected {sg}; yours {so}."
        gx, ox = "x" in str(mm.get("gold")), "x" in str(mm.get("opt"))
        if gx != ox:
            txt += ("\nThis is an X-propagation difference: state is still X (no reset yet) and the original "
                    "resolves it differently (if/else on an X condition takes the else branch). Restore the "
                    "original if/else/case structure for the registers feeding this output.")
        elif info.is_sequential and prev:
            txt += "\n(Sequential design: the difference may come from state built up in earlier cycles.)"
        return txt
    if st == "formal":
        return f"[formal] {vres.message}"
    return f"[{st}] {vres.message}"


def _fmt(v):
    """VCD bit-string -> readable value: small values in decimal, wide ones also in hex."""
    if v is None:
        return "?"
    s = str(v)
    if set(s) <= {"0", "1"}:
        n = int(s, 2)
        return str(n) if n < 16 else f"{n}(0x{n:x})"
    return "'b" + s
