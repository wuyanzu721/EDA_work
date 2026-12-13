"""Run one split of pinned, unmodified external RTL, offline, at default parameters."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import time
import zipfile

from agent.config import Config
from agent.optimizer import Budget, optimize
from agent.synth import lint, robust_gain


def inputs(folder, split, archives=None):
    source_file = "param-holdout.json" if split == "param" else "independent-inputs.json"
    manifest = json.loads(Path(__file__).with_name(source_file).read_text())
    for repo, source in manifest.items():
        for spec in source["items"]:
            if spec["split"] != ("held" if split == "param" else split):
                continue
            p = folder / (spec["name"] + ".v")
            if archives and not p.exists():
                # Read only pinned modules and never run repository scripts.
                with zipfile.ZipFile(archives / (source["ref"] + ".zip")) as archive:
                    matches = [f for f in archive.namelist() if f.partition("/")[2] == spec["path"]]
                    if len(matches) != 1:
                        raise ValueError(f"missing or ambiguous archive path {spec['path']}")
                    raw = archive.read(matches[0])
                if hashlib.sha256(raw).hexdigest() != spec["sha256"]:
                    raise ValueError(f"unexpected source file {spec['path']}")
                folder.mkdir(exist_ok=True, parents=True)
                with p.open("xb") as out:
                    out.write(raw)
            if hashlib.sha256(p.read_bytes()).hexdigest() != spec["sha256"]:
                raise ValueError(f"unexpected RTL for {repo}/{spec['path']}")
            yield p


def metrics(m):
    return [[r.area, r.delay, r.depth] for r in (m, m.alt)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("split", choices=("dev", "held", "param"))
    ap.add_argument("out", type=Path)
    ap.add_argument("--inputs", type=Path, default=Path("runs/independent-inputs"))
    ap.add_argument("--archives", type=Path, help="directory containing GitHub <commit>.zip files")
    ap.add_argument("--base", action="store_true")
    ap.add_argument("--no-next-arithmetic", action="store_true")
    args = ap.parse_args()
    sources = list(inputs(args.inputs, args.split, args.archives))
    args.out.mkdir(parents=True, exist_ok=False)
    cfg = Config()
    cfg.llm_key = ""
    cfg.jobs = 4
    cfg.logic_search = "off" if args.base else "fallback"
    cfg.next_arithmetic = not (args.base or args.no_next_arithmetic)
    rows = []
    for gold in sources:
        start = time.monotonic()
        st = optimize(cfg, str(gold), str(args.out/gold.stem),
                      budget=Budget(max_calls=0, call_limit=0, resynth="off",
                                    accept="proved", allow_relaxed=False))
        if st.usage.logical_calls:
            raise RuntimeError("unexpected API call")
        final = st.final
        if final and (st.final_tier != "strict" or not st.final_verify.ok or
                      st.final_verify.formal.status != "proved"):
            raise RuntimeError("insufficient proof")
        row = dict(name=gold.stem, top=st.top, next_arithmetic=cfg.next_arithmetic,
                   seconds=round(time.monotonic()-start, 3),
                   counts=dict(Counter(c.status for c in st.candidates)),
                   chosen=final.origin if final else None, error=st.error or None)
        if not st.error:
            valid, _, problems = lint(cfg, [str(gold)], st.top)
            row.update(input_lint_ok=valid, input_warnings=problems)
            m = final.synth if final else st.base
            row.update(base=metrics(st.base), result=metrics(m),
                       unmapped=[list(r.unmapped) for r in (st.base, st.base.alt)],
                       sequential=st.info.is_sequential, robust=bool(final and robust_gain(m, st.base)),
                       verification=st.final_verify.evidence() if final else None)
        rows.append(row)
        (args.out/"study.json").write_text(json.dumps(rows, indent=2)+"\n", encoding="utf-8")
        print("RESULT", gold.stem, row["counts"], row["chosen"], str(row["error"])[:120], flush=True)


if __name__ == "__main__":
    main()
