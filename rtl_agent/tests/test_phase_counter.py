from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.config import Config
from agent.formal import prove_seq
from agent.phase_counter import candidates
from agent.synth import analyze
from agent.verify import Verifier
from agent.verilog_utils import detect_top

SRC = (ROOT / 'cases/public/case5/rtl.v').read_text()
OTHER = (SRC.replace('verified_accu', 'dut').replace('count', 'phase')
         .replace('data_in', 'sample').replace('data_out', 'total')
         .replace('valid_in', 'advance').replace('valid_out', 'complete')
         .replace('[7:0]', '[4:0]').replace('[9:0]', '[6:0]'))


class PhaseTests(unittest.TestCase):
    def test_renamed_narrower(self):
        outputs = dict(candidates(OTHER, 'dut'))
        self.assertEqual(set(outputs), {'phase_gray', 'phase_wrap'})
        for rtl in outputs.values():
            self.assertIn('total <= total + sample;', rtl)
            self.assertNotIn('total_reg', rtl)

    def test_reject_unrecognized_logic(self):
        for old, new in [
            ('endmodule', 'wire tap; assign tap = count[0]; endmodule'),
            ('[1:0]', '[2:0]'), ("'d3", "'d2"), ('!valid_out |', '!valid_out &'),
            ('negedge rst_n', 'posedge rst_n'), ('count == 0', 'count == 1'),
            ('input               clk', 'input [1:0] clk'),
            ('output  reg', 'output wire'), ('data_out + data_in', 'data_out - data_in'),
            ('valid_out <= 1;', 'valid_out <= valid_in;'),
        ]:
            with self.subTest(change=new):
                mutated = SRC.replace(old, new, 1)
                self.assertNotEqual(SRC, mutated)
                self.assertEqual(list(candidates(mutated, 'verified_accu')), [])

    def test_public_scope(self):
        for i in range(1, 9):
            text = (ROOT / f'cases/public/case{i}/rtl.v').read_text()
            self.assertEqual(len(list(candidates(text, detect_top(text)))), 2 if i == 5 else 0)

    @unittest.skipUnless(all(shutil.which(t) for t in ('yosys', 'iverilog', 'vvp')), 'needs HDL tools')
    def test_prove_variants_and_reject_incorrect_pulse(self):
        cfg = Config()
        cfg.llm_key = ''
        for top, src in [('verified_accu', SRC), ('dut', OTHER)]:
            with self.subTest(module=top), tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp)
                gold, gate = p / 'gold.v', p / 'gate.v'
                gold.write_text(src)
                info, error = analyze(cfg, [str(gold)], top, src)
                self.assertIsNotNone(info, error)
                tb = [str(ROOT / 'tests/fixtures/accu_edges.v')] if top == 'verified_accu' else []
                v = Verifier(cfg, info, [str(gold)], str(p / 'sim'), accept='proved', course_tbs=tb)
                self.assertTrue(v.prepare()[0], v.gold.error)
                self.assertFalse(v.gold.dropped)
                variants = dict(candidates(src, top))
                for name, rtl in variants.items():
                    gate.write_text(rtl)
                    result = v.verify([str(gate)], name)
                    self.assertTrue(result.ok, result.to_dict())
                    self.assertEqual(result.formal.status, 'proved')
                gate.write_text(variants['phase_gray'].replace("== 2'd2", "== 2'd3"))
                self.assertEqual(v.verify([str(gate)], 'bad').stage, 'sim')
                proof = prove_seq(cfg, [str(gold)], [str(gate)], top, info, str(p / 'bad'),
                                  depth=10, timeout=15)
                self.assertEqual(proof.status, 'cex', proof.to_dict())
