"""Controlled comparison on six public, hash-checked Verilog modules."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import time

from agent.autonomous import POLICIES, MAX_ROUNDS, MAX_TRIALS
from agent.config import Config
from agent.optimizer import Budget, optimize
from agent.synth import robust_gain
from .independent_bench import inputs, metrics

CASES = ("serv_alu", "encoder_using_case", "axis_register", "axis_tap", "axis_rate_limit", "axis_frame_len")


def run(cfg, policy, gold, folder):
    cfg.decision_policy = policy
    calls = 0 if policy == "agent-rules" else MAX_ROUNDS
    start = time.monotonic()
    st = optimize(cfg, str(gold), str(folder), budget=Budget(max_calls=calls, call_limit=calls,
                  resynth="off", accept="proved", allow_relaxed=False, time_limit=300))
    if st.error:
        raise RuntimeError("evaluation failed for " + gold.stem)
    final = st.final
    result = final.synth if final else st.base
    if final and (st.final_tier != "strict" or not st.final_verify.ok or
                  st.final_verify.formal.status != "proved" or not robust_gain(result, st.base)):
        raise RuntimeError("unverified gain")
    usage = st.usage.to_dict()
    if usage["attempts"] > calls or len(st.candidates) > MAX_TRIALS:
        raise RuntimeError("budget exceeded")
    steps = json.loads((folder/"autonomous.json").read_text())["steps"]
    for step in steps:
        for key in ("goal", "diagnostic"):
            step.pop(key, None)
        for trial in step.get("outcomes", []):
            trial.pop("diagnostic", None)
    return dict(name=gold.stem, policy=policy, seconds=round(time.monotonic()-start, 2),
                baseline=metrics(st.base), result=metrics(result),
                input_sha256=hashlib.sha256(gold.read_bytes()).hexdigest(),
                output_sha256=hashlib.sha256((folder/"optimized.v").read_bytes()).hexdigest(),
                counts=dict(Counter(c.status for c in st.candidates)),
                winner=final.id if final else None, origin=final.origin if final else None,
                formal=st.final_verify.formal.status if final else None,
                attempts=usage["attempts"], cost_cny=usage["estimated_cost_known"] if not calls or
                usage["cost_complete"] else None, steps=steps)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--inputs", type=Path, default=Path("runs/independent-inputs"))
    args = ap.parse_args()
    sources = {p.stem:p for split in ("dev", "held") for p in inputs(args.inputs, split)}
    cfg = Config(env_file=args.env_file, overrides={"LLM_MAX_ATTEMPTS":"1", "LLM_TIMEOUT":"60",
                                                   "LLM_MODEL":"deepseek-flash"})
    if not cfg.llm_key:
        raise RuntimeError("missing API key")
    cfg.jobs = 4
    cfg.llm_currency = "CNY"
    cfg.llm_prices = {"input":1.0, "cached":0.02, "output":4.0}
    study = dict(model=cfg.llm_model, cny_per_million=cfg.llm_prices, rows=[])
    args.out.mkdir(parents=True, exist_ok=False)
    for name in CASES:
        for policy in POLICIES:
            row = run(cfg, policy, sources[name], args.out/policy/name)
            study["rows"].append(row)
            (args.out/"study.json").write_text(json.dumps(study, indent=2)+"\n")
            print("RESULT", name, policy, row["counts"], row["origin"], row["cost_cny"], flush=True)
            if any(s["action"] == "api-error" for s in row["steps"]):
                raise RuntimeError("API failure, remaining calls cancelled")


if __name__ == "__main__":
    main()
