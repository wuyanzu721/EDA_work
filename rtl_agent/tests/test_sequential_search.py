"""Generated RTL must keep control timing, widths and external observations."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.config import Config
from agent.formal import prove_seq
from agent.pipeline_rewrite import candidates as pipelines
from agent.register_rewrite import candidates as registers
from agent.synth import analyze
from agent.verify import Verifier
from agent.verilog_utils import detect_top
from pipeline_boundary_cases import Case, fixtures, render, testbench
from tools.audit_public import directed_tests


def public(idx):
    return (ROOT / f'cases/public/case{idx}/rtl.v').read_text()


class RegisterTests(unittest.TestCase):
    def test_register_scope_and_rename(self):
        for idx in range(1, 9):
            src = public(idx)
            rows = list(registers(src, detect_top(src)))
            self.assertEqual(len(rows), {6: 2, 8: 1}.get(idx, 0), idx)
        src = public(8).replace('NEG_DIVISOR', 'stored').replace('divisor', 'operand')
        _, rtl = next(registers(src, detect_top(src)))
        self.assertIn('assign stored_EXT = {|stored, stored};', rtl)
        self.assertIn('operand[7]', rtl)

    def test_no_unproven_extension(self):
        src = public(8)
        for a, b in [('sign & divisor[7]', 'sign & divisor[6]'),
                     ('1\'b1,divisor', '1\'b1,dividend'),
                     ('cnt <= 0;', 'cnt <= 0; NEG_DIVISOR <= 0;'),
                     ('endmodule', 'wire bit8 = NEG_DIVISOR[8]; endmodule'),
                     ('[8 :0] NEG_DIVISOR', '[9:0] NEG_DIVISOR')]:
            with self.subTest(change=b):
                changed = src.replace(a, b)
                self.assertNotEqual(changed, src)
                self.assertEqual(list(registers(changed, detect_top(src))), [])

    def test_zero_flag_preserves_unknown_control_paths(self):
        src = public(6)
        for _, rtl in registers(src, detect_top(src)):
            self.assertIn('if (EN == 0)', rtl)
            self.assertIn('else if (Rst == 0)', rtl)
            self.assertIn('FULL = ~|SP;', rtl)


@unittest.skipUnless(all(shutil.which(t) for t in ('yosys', 'iverilog', 'vvp')), 'needs HDL tools')
class SequentialHDLTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Config()
        self.cfg.llm_key = ''

    def test_pipeline_scope(self):
        for fixture in fixtures():
            if fixture.mutation:
                continue
            with self.subTest(case=fixture.name):
                src = render(fixture, False)
                rows = list(pipelines(self.cfg, src, 'dut'))
                eligible = fixture.name not in ('w1_d1', 'no_reset', 'signed_operands',
                                                 'independent_capture', 'extra_consumer')
                self.assertEqual(len(rows), int(eligible))
                if rows:
                    self.assertEqual(rows[0][2]['estimated_saved_bits'], (fixture.width-1)*fixture.delay)
        src = public(7)
        rows = list(pipelines(self.cfg, src, detect_top(src)))
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[0][2]['estimated_saved_bits'], 90)
        self.assertEqual(len(rows[0][2]['sum_relations']), 6)
        self.assertIn('sum4_ff3 + c3;', rows[0][1])
        self.assertIn('else if (stage3)', rows[0][1])

    def test_output_still_checked_under_stronger_proof(self):
        case = Case('shared_pause', width=5, delay=3, capture='shared', reset_a=2, reset_b=1)
        src = render(case, False)
        _, rtl, meta = next(pipelines(self.cfg, src, 'dut'))
        self.assertIn("6'd3", rtl)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            gold, gate, tb = p/'gold.v', p/'gate.v', p/'tb.v'
            gold.write_text(src)
            gate.write_text(rtl)
            tb.write_text(testbench(case))
            info, err = analyze(self.cfg, [str(gold)], 'dut', src)
            self.assertIsNotNone(info, err)
            v = Verifier(self.cfg, info, [str(gold)], str(p/'verify'), accept='proved', course_tbs=[str(tb)])
            self.assertTrue(v.prepare()[0])
            checked = v.verify([str(gate)], 'good', sum_relations=meta['sum_relations'])
            self.assertTrue(checked.ok, checked.to_dict())
            self.assertEqual(checked.formal.assumptions['proof_property'],
                             'outputs_shared_registers_and_pipeline_sums')
            # All internal sums remain correct while the observable carry is deliberately lost.
            gate.write_text(rtl.replace(' + ci;', ';'))
            result = prove_seq(self.cfg, [str(gold)], [str(gate)], 'dut', info, str(p/'bad'),
                               depth=8, timeout=12, sum_relations=meta['sum_relations'])
            self.assertEqual(result.status, 'cex', result.to_dict())
            self.assertNotEqual(result.attempts[0]['status'], 'proved')

    def test_stack_unknowns_distinguish_archived_and_new_candidates(self):
        src = public(6)
        gold = ROOT / 'cases/public/case6/rtl.v'
        archived = ROOT / 'results/score_20261204_full70/public/case6/optimized.v'
        info, err = analyze(self.cfg, [str(gold)], detect_top(src), src)
        self.assertIsNotNone(info, err)
        with tempfile.TemporaryDirectory() as tmp:
            v = Verifier(self.cfg, info, [str(gold)], tmp, accept='proved',
                         course_tbs=list(map(str, directed_tests('case6'))))
            self.assertTrue(v.prepare()[0])
            self.assertEqual(len(v.gold.course_tbs), 1)
            old = v.verify([str(archived)], 'archive')
            self.assertEqual(old.stage, 'sim')
            self.assertEqual(old.mismatch['signal'], 'FULL')
            rtl = dict(registers(src, detect_top(src)))['zero_flags_wrap']
            gate = Path(tmp)/'candidate.v'
            gate.write_text(rtl)
            check = v.verify([str(gate)], 'new')
            self.assertTrue(check.ok, check.to_dict())
