import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent import comb_portfolio as comb, decision
from agent.config import Config
from agent.optimizer import Candidate
from agent.synth import analyze
from agent.verify import Verifier


class DecisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.st = NS(cfg=NS(llm_max_tokens=500, decision_policy='tools'), llm=Mock(),
                     base=NS(describe=lambda: 'area 2', cells={}, ltp_path=[]),
                     budget=NS(time_limit=10), top='dut', src='module dut; endmodule',
                     elapsed=lambda: 0, calls_left=lambda: 2, error='', duplicate_rounds=0,
                     outdir=tmp.name, budget_left=lambda: True,
                     new_cand=lambda origin, strategy: Candidate('id', origin, strategy=strategy))

    def test_tools_only_schema_and_feedback(self):
        self.st.llm.chat.side_effect = [
            json.dumps(dict(action='increment', reason='a')),
            json.dumps(dict(action='stop', reason='b'))]
        def evaluate(st):
            for c in st.pending:
                c.status, c.problem = 'fail-sim', 'event mismatch'
        with patch.object(decision, 'portfolio', return_value={'increment': [('i','rtl')], 'zero_group': []}):
            decision.run(self.st, evaluate)
        self.assertFalse(self.st.error)
        second = self.st.llm.chat.call_args
        schema = second.kwargs['tool']['function']['parameters']
        self.assertNotIn('rtl', schema['properties'])
        self.assertEqual(schema['properties']['action']['enum'], ['zero_group','stop'])
        self.assertIn('event mismatch', second.args[0][1]['content'])

    def test_invalid_action_never_evaluated(self):
        for action in ('rewrite', 'unknown'):
            self.st.llm.chat.return_value = json.dumps(dict(action=action, reason='x'))
            with self.assertRaises(ValueError):
                decision.choose(self.st, ['increment'], [])

    def test_rewrite_contract(self):
        for rtl in ('', 'module wrong; endmodule', chr(96)+'include "x"\nmodule dut; endmodule'):
            self.st.llm.chat.return_value = json.dumps(dict(action='rewrite', reason='x', rtl=rtl))
            with self.assertRaises(ValueError):
                decision.choose(self.st, ['rewrite'], [])

    def test_fixed_policy_never_calls_model(self):
        self.st.cfg.decision_policy = 'fixed'
        with patch.object(decision, 'portfolio', return_value={'increment': [('i','rtl')]}):
            evaluate = Mock()
            decision.run(self.st, evaluate)
            evaluate.assert_called_once()
            self.st.llm.chat.assert_not_called()

    def test_increment_guard(self):
        src = 'module dut(input [7:0] a, input ci, output [7:0] y); assign y = a + ci; endmodule'
        self.assertEqual(len(comb._increments(src)['increment']), 4)
        for s in [src.replace('input ci', 'input [1:0] ci'), src.replace('input [', 'input signed ['),
                  src.replace('a + ci', 'a + ci + 1')]:
            self.assertFalse(comb._increments(s))


@unittest.skipUnless(all(shutil.which(t) for t in ('yosys', 'iverilog', 'vvp')), 'needs HDL tools')
class ShiftTests(unittest.TestCase):
    def test_vector_muxes_and_bad_padding(self):
        module = {'ports': {'x': {'direction': 'input', 'bits': [2,3,4,5]},
                            's': {'direction': 'input', 'bits': [6,7]},
                            'y': {'direction': 'output', 'bits': [8,9,10,11]}},
                  'cells': {}}
        for select, a, b, y in [(7,[2,3,4,5],[4,5,'0','0'],[12,13,14,15]),
                                 (6,[12,13,14,15],[13,14,15,'0'],[8,9,10,11])]:
            module['cells'][select] = {'type': '$mux', 'connections': {'S': [select], 'A': a, 'B': b, 'Y': y}}
        self.assertEqual(comb._right_shift(module), ('x','s','y',4,(1,0)))
        module['cells'][7]['connections']['B'][-1] = '1'
        self.assertIsNone(comb._right_shift(module))

    def test_recognition_and_unsupported_networks(self):
        cfg = Config()
        cfg.llm_key = ''
        src = (ROOT/'cases/public/case1/rtl.v').read_text()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            g = p/'reference.v'
            for old, new, expected in [('ins_17','stage_hi',3),
                                       ('.in1(in[7])','.in1(in[6])',0),
                                       ('sel(ctrl[2])','sel(ctrl[1])',0)]:
                text = src.replace('barrel_shifter','dut').replace(old,new,1)
                g.write_text(text)
                info, error = analyze(cfg, [str(g)], 'dut', text)
                self.assertIsNotNone(info, error)
                st = NS(cfg=cfg, top='dut', rtl_file=str(g), info=info, src=text)
                rows = list(comb.high_zero(st))
                self.assertEqual(len(rows), expected)
                if rows:
                    q = p/'gate.v'
                    q.write_text(rows[0][1])
                    v = Verifier(cfg,info,[str(g)],str(p/'verify'),accept='proved',unknown_inputs=True)
                    self.assertTrue(v.prepare()[0])
                    r = v.verify([str(q)],'shift')
                    self.assertTrue(r.ok, r.to_dict())
                    self.assertEqual(r.formal.status, 'proved')
