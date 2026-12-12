from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent.formal import FormalResult, prove_seq

class InvariantRoutingTests(unittest.TestCase):
    def result(self, status):
        r=FormalResult('seq');r.status=status;r.seconds=1;return r

    def test_complete_strengthened_proof(self):
        with patch('agent.formal._prove_seq',return_value=self.result('proved')) as run:
            r=prove_seq(None,[],[],'dut',NS(clocks=['clk']),'work')
            self.assertEqual(r.status,'proved');self.assertEqual(run.call_count,1)
            self.assertTrue(run.call_args.kwargs['strengthen'])

    def test_internal_counterexample_and_other_failures_fall_back(self):
        for status in ('cex','bounded','timeout','error','unknown'):
            with self.subTest(status=status), patch('agent.formal._prove_seq',
                    side_effect=[self.result(status),self.result('proved')]) as run:
                r=prove_seq(None,[],[],'dut',NS(clocks=['clk']),'work')
                self.assertEqual(r.status,'proved');self.assertEqual(run.call_count,2)
                self.assertEqual(r.attempts[0]['status'],status)
                self.assertEqual(r.seconds,2)

    def test_output_counterexample_is_preserved(self):
        with patch('agent.formal._prove_seq',side_effect=[self.result('cex'),self.result('cex')]):
            r=prove_seq(None,[],[],'dut',NS(clocks=['clk']),'work')
            self.assertEqual(r.status,'cex')

if __name__=='__main__':unittest.main()
