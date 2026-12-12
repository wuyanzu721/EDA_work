"""Recheck archived RTL against the public inputs without calling a model."""
import argparse
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.config import Config
from agent.synth import analyze, evaluate, gain_ok, robust_gain
from agent.util import write_json
from agent.verify import Verifier
from agent.verilog_utils import detect_top


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def directed_tests(case):
    fixtures = {'case1': 'shift_edges.v', 'case2': 'rounding_edges.v',
                'case5': 'accu_edges.v', 'case6': 'stack_edges.v',
                'case7': 'adder_edges.v', 'case8': 'divider_edges.v'}
    return [ROOT / 'tests/fixtures' / fixtures[case]] if case in fixtures else []


def audit(cfg, folder, case, alternatives):
    source = ROOT / 'cases/public' / case / 'rtl.v'
    tb = ROOT / 'cases/public/tb' / (case + '_tb.v')
    top = detect_top(source.read_text())
    info, error = analyze(cfg, [str(source)], top, source.read_text())
    if not info:
        raise RuntimeError(error)
    stimuli = [tb, *directed_tests(case)]
    v = Verifier(cfg, info, [str(source)], str(folder / case), budget='high',
                 accept='proved', formal_timeout=90, course_tbs=list(map(str, stimuli)), unknown_inputs=True)
    ready, error = v.prepare()
    if not ready or len(v.gold.course_tbs) != len(stimuli) or v.gold.dropped:
        raise RuntimeError(error or f'{case} missing required course stimulus')
    base = evaluate(cfg, [str(source)], top, 'full')
    if not base.ok or not base.alt or not base.alt.ok:
        raise RuntimeError(base.error)
    result = {'source_sha256': digest(source), 'testbench_sha256': {p.name: digest(p) for p in stimuli},
              'baseline': base.to_dict(), 'candidates': []}
    archived = ROOT / 'results/score_20261204_full70/public' / case / 'optimized.v'
    for index, path in enumerate([archived] + alternatives):
        metrics = evaluate(cfg, [str(path)], top, 'full')
        check = v.verify([str(path)], f'candidate_{index}')
        accepted = check.ok and check.formal is not None and check.formal.status == 'proved'
        row = {'source': 'main' if not index else path.parent.name,
               'sha256': digest(path), 'synthesis': metrics.to_dict(), 'verification': check.to_dict(),
               'gain': accepted and gain_ok(metrics, base),
               'robust': accepted and metrics.ok and metrics.alt is not None and robust_gain(metrics, base)}
        result['candidates'].append(row)
        print(case, row['source'], check.stage, metrics.area, metrics.delay,
              'gain', row['gain'], 'robust', row['robust'], flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--extra', action='append', default=[], metavar='CASE=RTL')
    args = parser.parse_args()
    cases = {f'case{i}': [] for i in range(1, 9)}
    for value in args.extra:
        case, _, file = value.partition('=')
        if case not in cases or not Path(file).is_file():
            parser.error(f'invalid candidate {value}')
        cases[case].append(Path(file).resolve())
    cfg = Config()
    cfg.llm_key = ''
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {'yosys': cfg.yosys_version(), 'liberty_sha256': digest(cfg.lib_file),
              'formal': 'proved', 'budget': 'high', 'comb_unknown_inputs': True, 'cases': {}}
    for name, alternatives in cases.items():
        report['cases'][name] = audit(cfg, args.out, name, alternatives)
        write_json(str(args.out / 'summary.json'), report)


if __name__ == '__main__':
    main()
