"""Recheck a local agent-study winner against pinned public RTL at other DATA_WIDTH settings."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from agent.config import Config
from agent.synth import analyze, evaluate, robust_gain
from agent.verify import Verifier
from .independent_bench import inputs, metrics


def set_width(text, width):
    changed, count = re.subn(r"(?m)^(\s*parameter\s+DATA_WIDTH\s*=\s*)\d+(?=\s*[,)])",
                             lambda match: match[1]+str(width), text)
    if count != 1 or not 1 <= width <= 256:
        raise ValueError("expected one integer DATA_WIDTH parameter and a width in 1..256")
    return changed


def replay(cfg, folder, gold, candidate, name):
    folder = folder.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    files = []
    for base, source in (("original", gold), ("candidate", candidate)):
        path = folder/(base+".v")
        path.write_text(source)
        files.append([str(path)])
    info, err = analyze(cfg, files[0], name, gold)
    if not info:
        raise ValueError(err)
    base, new = [evaluate(cfg, f, name, "full") for f in files]
    if not (base.ok and new.ok and base.alt.ok and new.alt.ok):
        raise ValueError("incomplete metrics")
    verifier = Verifier(cfg, info, files[0], str(folder/"verify"), budget="high",
                        formal_timeout=240, accept="proved", unknown_inputs=True)
    ok, err = verifier.prepare()
    if not ok:
        raise ValueError(err)
    result = verifier.verify(files[1], "replay")
    return dict(baseline=metrics(base), candidate=metrics(new), robust_gain=robust_gain(new, base),
                verified=result.ok, evidence=result.evidence())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("study", type=Path)
    ap.add_argument("name")
    ap.add_argument("--policy", choices=("agent", "agent-hybrid"), default="agent-hybrid")
    ap.add_argument("--inputs", type=Path, default=Path("runs/independent-inputs"))
    ap.add_argument("--widths", nargs="+", type=int, default=[8, 16, 32, 64])
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    cfg = Config()
    cfg.llm_key = ""
    sources = {p.stem:p for split in ("dev", "held") for p in inputs(args.inputs, split)}
    gold = sources[args.name].read_bytes()
    rows = json.loads((args.study/"study.json").read_text())["rows"]
    row, = [r for r in rows if r["policy"] == args.policy and r["name"] == args.name and r["winner"]]
    candidate = (args.study/args.policy/args.name/"optimized.v").read_bytes()
    if (hashlib.sha256(gold).hexdigest() != row["input_sha256"] or
            hashlib.sha256(candidate).hexdigest() != row["output_sha256"]):
        raise ValueError("unexpected RTL hash")
    args.out.mkdir(parents=True, exist_ok=False)
    results = []
    for width in args.widths:
        entry = replay(cfg, args.out/str(width), set_width(gold.decode(), width),
                       set_width(candidate.decode(), width), args.name)
        results.append(dict(width=width, **entry))
        (args.out/"replay.json").write_text(json.dumps(results, indent=2)+"\n")
        print(width, entry, flush=True)


if __name__ == "__main__":
    main()
