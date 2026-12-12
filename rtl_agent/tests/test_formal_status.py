"""Do not confuse solver progress, tool failure and completed equivalence proofs."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent.formal import _prove_seq as prove_seq
from agent.feedback import candidate_feedback
from agent.optimizer import Candidate, _repairable
from agent.verify import ACCEPTED_FORMAL, VerifyResult

BASE = "Base case for induction length 3 proven.\n"


class FormalStatusTests(unittest.TestCase):
    def run_log(self, log, rc=0):
        info = NS(clocks=["clk"], sync_resets={"Rst": 1}, async_resets={}, inputs=lambda: [])
        cfg = NS(yosys="yosys", modern_yosys=lambda: True)
        with tempfile.TemporaryDirectory() as root, \
                patch("agent.formal.run_cmd", return_value=(rc, log, "", 0.1)):
            result = prove_seq(cfg, ["gold.v"], ["gate.v"], "dut", info, root, depth=10)
            self.assertTrue(Path(root, "formal_seq.log").is_file())
            script = Path(root, "formal_seq.ys").read_text()
            self.assertIn("-set-at 1 in_Rst 1", script)
            self.assertNotIn("-set-at 1 in_EN", script)
        return result

    def test_external_timeout_keeps_progress_but_is_rejected(self):
        r = self.run_log(BASE + "[TIMEOUT]", -9)
        self.assertEqual((r.status, r.depth, r.stop_reason), ("timeout", 3, "timeout"))
        for policy in ACCEPTED_FORMAL.values():
            self.assertNotIn(r.status, policy)

    def test_internal_timeout_is_not_bounded(self):
        for ending in ("Interrupted SAT solver: TIMEOUT!", "Timeout occurred!"):
            r = self.run_log(BASE + ending)
            self.assertEqual(r.status, "timeout")

    def test_tool_failure_is_not_bounded(self):
        for rc in (0, 1):
            r = self.run_log(BASE + "ERROR: failed to import cell", rc)
            self.assertEqual((r.status, r.depth), ("error", 3))

    def test_depth_limit_is_inconclusive_not_proved(self):
        r = self.run_log(BASE + "Reached maximum number of time steps -> proof failed.")
        self.assertEqual((r.status, r.stop_reason), ("bounded", "depth_limit"))
        self.assertNotIn(r.status, ACCEPTED_FORMAL["proved"])
        self.assertEqual(r.to_dict()["requested_depth"], 10)
        self.assertEqual(r.to_dict()["assumptions"]["reset_at_step_1"], {"Rst": 1})
        v = VerifyResult()
        v.formal = r
        self.assertNotIn("PASS", v.evidence())

    def test_partial_log_is_not_bounded(self):
        r = self.run_log(BASE)
        self.assertEqual((r.status, r.depth), ("unknown", 3))

    def test_completed_induction(self):
        r = self.run_log(BASE + "Induction step proven: SUCCESS!")
        self.assertEqual((r.status, r.stop_reason), ("proved", "induction_proved"))

    def test_nonzero_exit_cannot_be_proved(self):
        r = self.run_log(BASE + "Induction step proven: SUCCESS!", 1)
        self.assertEqual(r.status, "error")

    def test_base_counterexample_distinct_from_induction_failure(self):
        r = self.run_log(BASE + "SAT temporal induction proof finished - model found for base case: FAIL!")
        self.assertEqual((r.status, r.stop_reason), ("cex", "base_counterexample"))
        r = self.run_log(BASE + "Induction step failed.\nReached maximum number of time steps")
        self.assertEqual(r.status, "bounded")
        self.assertIsNone(r.trace)

    def test_feedback_and_local_routing_do_not_request_rtl_repair_for_timeout(self):
        c = Candidate("c01", "init", strategy="logic")
        c.status, c.repairable = "fail-formal", True
        c.verify = VerifyResult()
        c.verify.formal = self.run_log(BASE + "[TIMEOUT]", -9)
        fb = candidate_feedback(c)
        self.assertEqual(fb["category"], "verification_inconclusive")
        self.assertEqual(fb["formal_stop_reason"], "timeout")
        self.assertEqual(fb["formal_completed_base_depth"], 3)
        st = NS(candidates=[c], cfg=NS(rewrite_mode="blocks-tool"), best_key=lambda: ())
        self.assertEqual(_repairable(st), [])
        c.verify.formal.status = "error"
        self.assertEqual(candidate_feedback(c)["category"], "verification_tool_error")


if __name__ == "__main__":
    unittest.main()
