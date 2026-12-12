"""Fixed development and held-out RTL families. No API calls."""
import argparse
import hashlib
import json
from pathlib import Path
import time

from agent.config import Config
from agent.optimizer import Budget, optimize
from agent.synth import robust_gain


def designs(split):
    for w in {"dev": (6, 10), "held": (7, 13)}[split]:
        vec = f"[{w-1}:0]"
        add = f"input {vec} a, b, input ci, output [{w}:0] total"
        clk = "input clk, rst, en"
        inputs = f"input {vec} a, b, c"
        output = f"output {vec} y"
        reg = f"output reg {vec} y"
        small = f"[{w//2-1}:0]"
        cases = {
            "carry_flag": (add + ", output empty",
                           "assign total = a + b + ci;\nassign empty = (total == 0);"),
            "round": (f"input {vec} data, input inc, {output}, output zero",
                      "assign y = data + inc;\nassign zero = (data == 0);"),
            "offset": (f"{inputs}, input {vec} bias, output {vec} x, y, z, output hit",
                       "assign x = a - bias;\nassign y = b - bias;\nassign z = c - bias;\nassign hit = (y == 0);"),
            "select_sum": (f"{inputs}, input sel, {output}",
                           "assign y = sel ? (a + b) : (a + c);"),
            "mix": (f"{inputs}, input {vec} d, {output}, output {vec} z",
                    "assign y = a + b + c;\nassign z = c + d + a;"),
            "mac": (f"input {small} a, b, input {vec} acc, {output}",
                    "assign y = a * b + acc;"),
            "rotate": (f"input {vec} data, input [{w.bit_length()-1}:0] count, {output}",
                       f"assign y = (data >> count) | (data << ({w} - count));"),
            "wrap": (f"{clk}, input {vec} limit, {reg}",
                     "always @(posedge clk)\n  if (rst) y <= 0;\n"
                     "  else if (en) y <= (y == limit) ? 0 : y + 1'b1;"),
            "pipeline": (f"{clk}, input {vec} a, b, input ci, output reg [{w}:0] total",
                         f"reg {vec} u, v;\nreg carry;\nalways @(posedge clk) begin\n"
                         "  if (rst) begin u <= 0; v <= 0; carry <= 0; total <= 0; end\n"
                         "  else if (en) begin u <= a; v <= b; carry <= ci; total <= u + v + carry; end\nend"),
            "select_acc": (f"{clk}, input {vec} a, b, input sel, {reg}",
                           "always @(posedge clk)\n  if (rst) y <= 0;\n"
                           "  else if (en) y <= sel ? (y + a) : (y + b);"),
        }
        for family, (ports, body) in cases.items():
            name = f"{family}_{w}"
            yield name, f"module {name}({ports});\n{body}\nendmodule\n"


def metrics(m):
    return [[r.area, r.delay, r.depth] for r in (m, m.alt)]


def run(split, out, mode):
    out.mkdir(parents=True, exist_ok=False)
    cfg = Config()
    cfg.llm_key = ""
    cfg.jobs = 4
    cfg.transfer_search = mode
    rows = []
    for name, src in designs(split):
        gold = out / (name + ".v")
        gold.write_text(src, encoding="utf-8")
        start = time.monotonic()
        st = optimize(cfg, str(gold), str(out/name),
                      budget=Budget(max_calls=0, call_limit=0, resynth="off",
                                    accept="proved", allow_relaxed=False))
        if st.error or not st.base.alt or not st.base.alt.ok:
            raise RuntimeError((name, st.error or "alternate baseline failed"))
        final = st.final
        m = final.synth if final else st.base
        if final and (not m.alt or not m.alt.ok or not st.final_verify or not st.final_verify.ok
                      or st.final_tier != "strict" or st.final_verify.formal.status != "proved"):
            raise RuntimeError((name, "missing verification/alternate flow"))
        if st.usage.logical_calls:
            raise RuntimeError((name, "unexpected API call"))
        row = dict(name=name, mode=mode, split=split, sha256=hashlib.sha256(gold.read_bytes()).hexdigest(),
                   base=metrics(st.base), result=metrics(m), count=len(st.candidates),
                   chosen=final.origin if final else None, parent=final.parent if final else None,
                   children=sum(bool(c.parent) for c in st.candidates),
                   robust=bool(final and robust_gain(m, st.base)),
                   verification=st.final_verify.evidence() if final else None,
                   seconds=round(time.monotonic()-start, 3))
        rows.append(row)
        (out/"transfer.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
        print("RESULT", name, row["count"], row["chosen"], row["robust"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("split", choices=("dev", "held"))
    parser.add_argument("out", type=Path)
    parser.add_argument("--mode", default="rotate", choices=("base", "rotate", "first", "single", "frontier"))
    args = parser.parse_args()
    run(args.split, args.out, args.mode)
