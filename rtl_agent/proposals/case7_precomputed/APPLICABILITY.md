This candidate motivates a precomputed-sum rule, but the current repository does not yet recognize arbitrary RTL for this rule. `tests/pipeline_boundary_cases.py` generates synthetic gold/candidate pairs from explicit metadata. Its eligibility result is a test contract, not an RTL analysis result.

Initial automatic scope should require:

- A single clock and equal-width unsigned operands wider than one bit.
- Matching operand capture events, reset behavior and stage-by-stage enables.
- No additional consumer requiring the original operand values.
- Full W+1-bit sum storage, unchanged delay length, original carry injection point, output enable and hold behavior.
- A reset value consistent with the original operand pair at each stage.
- Proof, strict simulation and synthesis measurements for every emitted candidate.

Conservatively defer signed operands, unknown reset expressions, unreset chains and nonzero resets until their additional obligations are implemented. A known nonzero reset can be valid if the replacement reset is the exact full-width sum; this is tested, not universally inferred. Width one is semantically valid in the fixture but offers no register-bit saving.

The test matrix covers widths 1/2/4/8/16; delays 1/2/3; unconditional/shared capture; output hold; synchronous/asynchronous, active-high/low, absent and nonzero reset. Negative fixtures exercise independent enables, extra consumers, signedness, lost carry width, wrong delay, wrong reset mapping and lost output hold. Directed X/Z simulation supplements binary formal proof; it is finite coverage.

Run the existing unittest discovery suite in the configured Linux environment. The real-tool regression runs all 19 pairs and requires 12 full proofs and 7 observable simulation mismatches plus independent formal counterexamples. PPA measurements are stored separately in runs/pipeline-boundary-20261211; correctness does not guarantee area/timing improvement on other hardware.
