"""Reproducible public-case experiments. No API calls in baseline/offline modes."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
import contextlib
import shutil

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from agent.config import Config
from agent.synth import analyze, evaluate
from agent.verify import Verifier
from agent.util import write_json
from run import run_one
from tools.audit_public import directed_tests


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_files():
    files = [ROOT / "run.py", ROOT / "experiment.py"]
    for folder in ("agent", "tools", "tests"):
        files += sorted((ROOT / folder).rglob("*.py"))
    return files


def command_output(args):
    try:
        r = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=20)
        return (r.stdout + r.stderr).strip()
    except Exception as e:
        return type(e).__name__


def make_manifest(cfg, args, out, cases):
    hashes = {str(f.relative_to(ROOT)).replace("\\", "/"): digest(f) for f in source_files()}
    with zipfile.ZipFile(out / "source.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for rel in hashes:
            z.write(ROOT / rel, rel)
    return {"schema_version": 1, "mode": args.mode, "feedback": args.feedback,
            "rewrite_mode": args.rewrite, "guidance": getattr(args,'guidance','off'), "platform": platform.platform(),
            "decision_policy": args.policy,
            "transfer_search": args.transfer_search,
            "case_decode": cfg.case_decode,
            "logic_search": cfg.logic_search,
            "next_arithmetic": cfg.next_arithmetic,
            "model": cfg.llm_model if args.mode == "ai" else None,
            "endpoint": cfg.llm_base if args.mode == "ai" else None,
            "max_calls_per_case": args.max_calls if args.mode == "ai" else 0,
            "max_attempts_per_call": cfg.llm_max_attempts, "max_output_tokens": cfg.llm_max_tokens,
            "prices_per_million": cfg.llm_prices, "currency": cfg.llm_currency,
            "budget": args.budget, "resynth": args.resynth, "arithmetic": not args.no_arithmetic,
            "accept": "proved", "allow_relaxed": False, "metric": "full", "comb_unknown_inputs": True,
            "repeat": args.repeat, "cases": cases, "python": platform.python_version(),
            "yosys": command_output([cfg.yosys, "-V"]), "iverilog": command_output([cfg.iverilog, "-V"]),
            "liberty_sha256": digest(cfg.lib_file), "source_files": hashes,
            "source_sha256": hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(),
            "git_head": command_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"]),
            "upstream_snapshot": "b708e05146a86a3e2178aea981261407ed41d60b",
            "inputs": {case: {"rtl": digest(ROOT / "cases/public" / case / "rtl.v"),
                               "tb": digest(ROOT / "cases/public/tb" / (case + "_tb.v")),
                               "directed": {p.name: digest(p) for p in directed_tests(case)}} for case in cases},
            "note": "Working-tree source.zip, not git_head alone, identifies this experiment. "
                    "ABC library timing is not routed STA or a confirmed TA acceptance configuration."}


def baseline(cfg, rtl, tb, out, extra=()):
    src = rtl.read_text(encoding="utf-8")
    from agent.verilog_utils import detect_top
    top = detect_top(src)
    info, error = analyze(cfg, [str(rtl)], top, src)
    if not info:
        raise RuntimeError(error)
    metrics = evaluate(cfg, [str(rtl)], top)
    with contextlib.nullcontext(str(out / "verification_work")) as work:
        verifier = Verifier(cfg, info, [str(rtl)], work, accept="proved", course_tbs=[str(tb), *extra], unknown_inputs=True)
        ok, error = verifier.prepare()
        verified = verifier.verify([str(rtl)], "self") if ok else None
        result = {"top": top, "status": "baseline" if metrics.ok and ok and verified.ok else "error",
                  "error": metrics.error or error or (verified.message if verified and not verified.ok else ""), "baseline": metrics.to_dict(),
                  "optimized": metrics.to_dict(), "verification": verified.to_dict() if verified else None,
                  "usage": {"total_tokens": 0, "logical_calls": 0, "attempts": 0},
                  "note": "Self-check of input and verifier; bounded evidence is not a full proof."}
    write_json(str(out / "result.json"), result)
    return result


FIELDS = ["experiment", "mode", "model", "feedback", "repeat", "case", "status", "error",
          "area_before", "area_after", "area_change_pct", "delay_before_ps", "delay_after_ps",
          "delay_change_pct", "register_area", "verification", "formal", "robust_gain",
          "tokens", "logical_calls", "http_attempts", "estimated_cost_known", "cost_complete", "runtime_s"]


def row_for(manifest, d, folder, rep, case):
    b, o, u = d.get("baseline") or {}, d.get("optimized") or {}, d.get("usage") or {}
    v = d.get("verification") or {}
    def pct(k):
        return round(100 * (o[k] / b[k] - 1), 3) if b.get(k) and o.get(k) is not None else None
    return dict(zip(FIELDS, [str(folder), manifest["mode"], manifest["model"], manifest["feedback"],
                rep, case, d.get("status"), d.get("error"), b.get("area"), o.get("area"), pct("area"),
                b.get("delay"), o.get("delay"), pct("delay"), o.get("seq_area"), v.get("evidence"),
                (v.get("formal") or {}).get("status"), d.get("robust_gain"), u.get("total_tokens"),
                u.get("logical_calls"), u.get("attempts"), u.get("estimated_cost_known"), u.get("cost_complete"),
                d.get("experiment_runtime_s", d.get("runtime_s"))]))


def save_table(path, rows):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    from agent.autonomous import MAX_ROUNDS, POLICIES
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mode", choices=["baseline", "offline", "ai", "compare"])
    ap.add_argument("--cases", nargs="+", default=["all"], help="all, or numbers e.g. 3 6 7")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--feedback", choices=["on", "off"], default="on")
    ap.add_argument("--model", default=None)
    ap.add_argument("--rewrite", choices=["whole", "local", "blocks", "blocks-json", "blocks-tool", "expressions-tool", "comb-tool"], default="whole")
    ap.add_argument('--guidance', choices=['off','on','scoped','pipeline'], default='off')
    ap.add_argument('--policy', choices=['default', 'fixed', 'direct', 'tools', 'hybrid', *POLICIES], default='default',
                    help='experimental policies replace the ordinary search graph for comparison')
    ap.add_argument("--max-calls", type=int, default=2)
    ap.add_argument("--max-attempts", type=int, default=2)
    ap.add_argument("--budget", choices=["quick", "normal", "high"], default="quick")
    ap.add_argument("--resynth", choices=["off", "full", "fallback"], default="off")
    ap.add_argument("--no-arithmetic", action="store_true")
    ap.add_argument("--no-case-decode", action="store_true", help="disable case factoring for comparisons")
    ap.add_argument("--no-next-arithmetic", action="store_true", help="disable next-state arithmetic fallback")
    ap.add_argument("--logic-search", choices=("off", "fallback", "all"), nargs="?", const="all",
                    default="fallback", help="regroup logic and split counters when ordinary rules emit nothing")
    ap.add_argument("--transfer-search", choices=["base", "rotate", "first", "single", "frontier"],
                    help="base reproduces prior arithmetic search, rotate is the new strict default")
    ap.add_argument("--out", help="new directory; existing directory is refused")
    ap.add_argument("--inputs", nargs="+", help="experiment directories for compare")
    args = ap.parse_args(argv)
    uses_rules = args.policy in ("default", "agent-rules", "agent-hybrid")
    if args.policy in ("agent", "agent-hybrid"):
        if args.model and args.model != "deepseek-flash":
            ap.error("autonomous search requires deepseek-flash")
        args.model = "deepseek-flash"
        args.max_attempts = 1
        args.max_calls = min(MAX_ROUNDS, args.max_calls)
    if args.logic_search == "all" and (args.mode != "offline" or args.policy != "default" or args.no_arithmetic):
        ap.error("logic search requires the ordinary offline arithmetic pipeline")
    if args.transfer_search is None:
        args.transfer_search = ("rotate" if args.mode in ("offline", "ai") and uses_rules
                                and not args.no_arithmetic else "base")
    if args.transfer_search in ("first", "single", "frontier") and (
            args.mode != "offline" or args.policy != "default" or args.no_arithmetic or args.resynth != "off"):
        ap.error("transfer search requires ordinary offline arithmetic search without resynthesis")
    if args.policy != 'default':
        expected = 'offline' if args.policy in ('fixed', 'agent-rules') else 'ai'
        if (args.mode != expected or args.guidance != 'off' or args.rewrite != 'whole'
                or args.no_arithmetic or args.feedback != 'on' or args.resynth != 'off'):
            ap.error(f'{args.policy} requires {expected} with default search flags')
    if args.guidance in ('on','scoped') and args.rewrite != 'blocks-tool':
        ap.error('evidence guidance currently supports the frozen blocks-tool interface only')
    if args.guidance == 'pipeline' and args.rewrite != 'whole':
        ap.error('pipeline guidance requires whole mode for coordinated register changes')
    if args.repeat < 1 or args.max_calls < 0 or not 1 <= args.max_attempts <= 10:
        ap.error("repeat >= 1, max-calls >= 0, max-attempts between 1 and 10 required")
    cases = [f"case{i}" for i in range(1, 9)] if args.cases == ["all"] else list(dict.fromkeys(
        c if c.startswith("case") else "case" + c for c in args.cases))
    if any(c not in [f"case{i}" for i in range(1, 9)] for c in cases):
        ap.error("cases must be 1..8 or all")
    out = Path(args.out).resolve() if args.out else ROOT / "runs" / (
        args.mode + "-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6])
    if out.exists():
        ap.error("output already exists; use a new directory to preserve history")
    if args.mode == "compare":
        if not args.inputs:
            ap.error("compare requires --inputs DIR1 DIR2 ...")
        rows = []
        manifests = []
        for folder in args.inputs:
            p = Path(folder)
            manifests.append(json.loads((p / "manifest.json").read_text(encoding="utf-8")))
            with (p / "summary.csv").open(encoding="utf-8-sig", newline="") as f:
                rows.extend(csv.DictReader(f))
        out.mkdir(parents=True)
        save_table(out / "comparison.csv", rows)
        write_json(str(out / "conditions.json"), manifests)
        differences = [k for k in ("source_sha256", "liberty_sha256", "yosys", "model", "feedback", "rewrite_mode", "guidance",
                                   "max_calls_per_case", "max_attempts_per_call", "budget", "resynth",
                    "arithmetic", "inputs", "comb_unknown_inputs", "decision_policy", "transfer_search", "case_decode",
                    "logic_search")
                       if any(m.get(k) != manifests[0].get(k) for m in manifests[1:])]
        write_json(str(out / "comparison-notes.json"), {
            "differing_conditions": differences,
            "note": "Raw per-case results, not a causal ranking. For a feedback ablation keep all other "
                    "settings identical and use multiple repeats; model sampling remains stochastic."})
        print(f"Comparison: {out / 'comparison.csv'} (conditions.json records differing settings)")
        return 0
    overrides = {"LLM_MAX_ATTEMPTS": str(args.max_attempts)}
    if args.model:
        overrides["LLM_MODEL"] = args.model
    cfg = Config(overrides=overrides)
    cfg.rewrite_mode = args.rewrite
    cfg.decision_policy = args.policy
    cfg.transfer_search = args.transfer_search
    cfg.case_decode = not args.no_case_decode and not args.no_arithmetic and uses_rules
    cfg.logic_search = (args.logic_search if uses_rules and not args.no_arithmetic
                        and args.mode in ("offline", "ai") else "off")
    cfg.next_arithmetic = not args.no_next_arithmetic and cfg.logic_search != "off"
    cfg.evidence_guidance = args.guidance in ('on','scoped')
    cfg.pipeline_guidance = args.guidance == 'pipeline'
    cfg.guidance_mode = args.guidance
    if args.mode == "ai" and not cfg.llm_model.lower().startswith("deepseek"):
        ap.error("this experiment is restricted to DeepSeek models")
    cfg.structured_feedback = args.feedback == "on"
    if cfg.check_tools():
        ap.error("missing tools: " + ", ".join(cfg.check_tools()))
    if args.mode == "ai" and not cfg.llm_key:
        ap.error("configure LLM_API_KEY in the ignored .env first")
    if args.mode != "ai":
        cfg.llm_key = ""
    out.mkdir(parents=True)
    manifest = make_manifest(cfg, args, out, cases)
    write_json(str(out / "manifest.json"), manifest)
    shutil.copyfile(cfg.lib_file, out / "library.lib")
    cfg.lib_file = str(out / "library.lib")
    print(f"Experiment: {out}", flush=True)
    if args.mode == "ai":
        print(f"Budget ceiling: {len(cases) * args.repeat * args.max_calls} logical calls; "
              f"{len(cases) * args.repeat * args.max_calls * args.max_attempts} HTTP attempts", flush=True)
    rows, failed = [], False
    for rep in range(1, args.repeat + 1):
        for case in cases:
            dest = out / f"repeat{rep}" / case
            dest.mkdir(parents=True)
            cfg.synth_artifacts = str(dest / "synthesis")
            rtl, tb = ROOT / "cases/public" / case / "rtl.v", ROOT / "cases/public/tb" / (case + "_tb.v")
            # Preserve the exact input pair alongside the source snapshot.
            shutil.copyfile(rtl, dest / "input.v")
            shutil.copyfile(tb, dest / "stimulus.v")
            rtl, tb = dest / "input.v", dest / "stimulus.v"
            extra = [shutil.copyfile(p, dest / p.name) for p in directed_tests(case)]
            extra = list(map(str, extra))
            start = time.monotonic()
            try:
                if args.mode == "baseline":
                    d = baseline(cfg, rtl, tb, dest, extra)
                else:
                    # All experiments use the same strict policy and metric.
                    with (dest / "console.log").open("w", encoding="utf-8") as log, contextlib.redirect_stderr(log):
                        st = run_one(cfg, str(rtl), str(dest), None, args.budget, True,
                                     resynth=args.resynth, allow_relaxed=False, accept="proved", tbs=[str(tb), *extra],
                                     arithmetic=not args.no_arithmetic,
                                     call_limit=args.max_calls if args.mode == "ai" else 0, metric="full")
                    # Keep verification evidence under the experiment, rather than temporary storage.
                    shutil.move(st.workdir, str(dest / "verification_work"))
                    d = json.loads((dest / "result.json").read_text(encoding="utf-8"))
                    records = d.get("usage", {}).get("records", [])
                    if records and all(r.get("status") in ("http_error", "transport_error") for r in records):
                        d["status"] = "api-error"
                        d["error"] = "all API attempts failed; inspect llm/usage.json"
                failed |= d.get("status") in ("error", "api-error")
            except Exception as e:
                message = str(e).replace(cfg.llm_key, "<redacted>") if cfg.llm_key else str(e)
                d = {"status": "error", "error": type(e).__name__ + ": " + message}
                write_json(str(dest / "result.json"), d)
                failed = True
            d["experiment_runtime_s"] = round(time.monotonic() - start, 2)
            write_json(str(dest / "result.json"), d)
            rows.append(row_for(manifest, d, out, rep, case))
            save_table(out / "summary.csv", rows)
            write_json(str(out / "summary.json"), rows)
            print(f"repeat {rep} {case}: {d['status']} {d.get('error', '')}", flush=True)
    print(f"Results: {out / 'summary.csv'}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
