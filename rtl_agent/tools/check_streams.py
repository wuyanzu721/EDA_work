"""Compare a fixed rewrite with reoptimization at five interface configurations."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

from agent.config import Config
from agent.optimizer import Budget, optimize
from agent.synth import evaluate, robust_gain
from agent.verify import Verifier
from tools.independent_bench import inputs, metrics


# Same configurations as the HDL traffic test.
CONFIGS = [(8, 4, 0), (16, 7, 1), (32, 8, 0), (64, 16, 1), (128, 33, 1)]
CASES = (("axis_frame_len", "dev", "trial_len"), ("axis_rate_limit", "held", "trial_rate"))


def override(source, values):
    for key, value in values.items():
        pattern = rf"(\bparameter\s+{key}\s*=\s*)\d+\b"
        source, n = re.subn(pattern, lambda m: m[1] + str(value), source)
        if n != 1:
            raise ValueError(f"ambiguous parameter {key}")
    return source


def run(cfg, out, top, original, fixed, params):
    out.mkdir()
    reference, candidate = out/"reference.v", out/"fixed.v"
    reference.write_text(override(original, params))
    candidate.write_text(override(fixed, params))
    state = optimize(cfg, str(reference), str(out/"run"),
                     budget=Budget(max_calls=0, call_limit=0, resynth="off",
                                   accept="proved", allow_relaxed=False))
    if state.error or state.usage.logical_calls:
        raise RuntimeError(state.error or "unexpected API call")
    chosen = state.final
    if chosen and (state.final_tier != "strict" or state.final_verify.formal.status != "proved"
                   or not robust_gain(chosen.synth, state.base)):
        raise RuntimeError(f"insufficient evidence for {top} {params}")
    if not chosen and (out/"run"/"optimized.v").read_text() != reference.read_text():
        raise RuntimeError("fallback did not retain the input")
    result = evaluate(cfg, [str(candidate)], top)
    if not result.ok or not result.alt.ok:
        raise RuntimeError(result.error or "alternate synthesis failed")
    verifier = Verifier(cfg, state.info, [str(reference)], str(out/"verify"),
                        budget="high", accept="proved", unknown_inputs=True)
    ready, error = verifier.prepare()
    if not ready:
        raise RuntimeError(error)
    check = verifier.verify([str(candidate)], "fixed")
    return dict(name=top, parameters=params, base=metrics(state.base),
                fixed=metrics(result), fixed_evidence=check.evidence(), fixed_ok=check.ok,
                fixed_gain=bool(check.ok and robust_gain(result, state.base)),
                selected=chosen.origin if chosen else None,
                selected_metrics=metrics(chosen.synth if chosen else state.base),
                selected_evidence=state.final_verify.evidence() if chosen else None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--inputs", type=Path, default=Path("runs/independent-inputs"))
    args = ap.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    cfg = Config()
    cfg.llm_key = ""
    cfg.jobs = 4
    files, rows = [], []
    for top, split, alias in CASES:
        original = next(p for p in inputs(args.inputs, split) if p.stem == top).resolve()
        state = optimize(cfg, str(original), str(out/top),
                         budget=Budget(max_calls=0, call_limit=0, resynth="off",
                                       accept="proved", allow_relaxed=False))
        if not state.final or not robust_gain(state.final.synth, state.base):
            raise RuntimeError(f"no verified default-parameter gain on {top}")
        fixed = (out/top/"optimized.v").read_text()
        renamed = out/(alias+".v")
        text, n = re.subn(rf"\bmodule\s+{top}\b", "module "+alias, fixed)
        if n != 1:
            raise ValueError(f"cannot rename {top}")
        renamed.write_text(text)
        files.extend([original, renamed])
        for w, length, side in CONFIGS:
            params = dict(DATA_WIDTH=w)
            if top == "axis_frame_len":
                params.update(LEN_WIDTH=length)
            else:
                params.update(ID_ENABLE=side, DEST_ENABLE=side)
            row = run(cfg, out/f"{top}-{w}", top, original.read_text(), fixed, params)
            row["default_output_sha256"] = hashlib.sha256(fixed.encode()).hexdigest()
            rows.append(row)
            print(top, w, row["fixed_ok"], row["fixed_gain"], row["selected"], flush=True)
            (out/"sweep.json").write_text(json.dumps(rows, indent=2)+"\n")
    bench = Path(__file__).resolve().parents[1]/"tests/fixtures/stream_compare.v"
    subprocess.run([cfg.iverilog, "-g2012", "-s", "tb", "-o", "sim", bench, *files],
                   cwd=out, timeout=60, check=True)
    log = subprocess.check_output([cfg.vvp, "sim"], cwd=out, text=True, timeout=90)
    if log.count("accepted=") != len(CONFIGS):
        raise RuntimeError("missing traffic coverage")
    (out/"traffic.txt").write_text(log)


if __name__ == "__main__":
    main()
