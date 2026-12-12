import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import optimizer as opt


class DuplicateRTLTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.st = NS(src='module dut; endmodule\n', top='dut', candidates=[],
                     best=None, base=NS(area=10, ok=True), best_key=lambda: opt.BASELINE_KEY,
                     cfg=NS(jobs=3), history=[], outdir=folder.name, error='',
                     budget=NS(resynth='off'), duplicate_rounds=0)

    def run_batch(self, *sources):
        pending = []
        for source in sources:
            c = opt.Candidate(str(len(self.st.candidates)), 'init', strategy='logic')
            c.response = '```verilog\n' + source + '```'
            self.st.candidates.append(c)
            pending.append(c)
        self.st.pending = pending
        def prepare(st, c):
            c.status = 'no-gain'
        with patch.object(opt, '_prepare', side_effect=prepare) as synth:
            opt.node_evaluate(self.st)
        return pending, synth.call_count

    def test_batch_and_history_skip_before_synthesis(self):
        rtl = 'module dut; wire a; endmodule\n'
        batch, count = self.run_batch(rtl, rtl, self.st.src)
        self.assertEqual(count, 1)
        self.assertEqual(batch[1].feedback['duplicate_of'], batch[0].id)
        self.assertEqual(batch[2].duplicate_of, 'original')
        self.assertEqual(self.st.duplicate_rounds, 0)
        self.assertEqual(self.run_batch(rtl)[1], 0)
        self.assertEqual(self.run_batch(rtl)[1], 0)
        self.assertEqual(opt.route_after_evaluate(self.st), 'finalize')
        self.assertEqual(self.run_batch('module dut; wire b; endmodule\n')[1], 1)
        self.assertEqual(self.st.duplicate_rounds, 0)

    def test_retry_after_incomplete_proof(self):
        rtl = 'module dut; wire a; endmodule\n'
        batch, _ = self.run_batch(rtl)
        batch[0].status = 'fail-formal'
        batch[0].verify = NS(formal=NS(status='timeout'))
        self.assertEqual(self.run_batch(rtl)[1], 1)

    def test_malformed_response_does_not_count_as_duplicate(self):
        batch, count = self.run_batch('missing module')
        self.assertEqual(count, 0)
        self.assertEqual(batch[0].status, 'format')
        self.assertTrue(batch[0].repairable)
        self.assertEqual(self.st.duplicate_rounds, 0)
