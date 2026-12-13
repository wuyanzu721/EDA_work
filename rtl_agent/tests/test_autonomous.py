import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from agent.autonomous import _step, run
from agent.llm import LLMError
from agent.optimizer import Budget, OptState
from agent.synth import SynthResult, path_gates
from tools.agent_replay import set_width

SRC = "module top(input a, output y);\n// passthrough\nassign y = a;\nendmodule\n"


def request(**kw):
    return json.dumps(dict(dict(action="edit", source="original", goal="try sharing",
                                start=2, end=3, replacements=["assign y = ~a;"]), **kw))


class TestAutonomous(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        path = Path(root.name)/"top.v"
        path.write_text(SRC)
        cfg = SimpleNamespace(decision_policy="agent", llm_model="deepseek-flash", llm_max_attempts=1,
                              llm_base="https://api.deepseek.com", llm_key="test", llm_max_tokens=1250)
        self.state = st = OptState(cfg, str(path), "top", root.name,
                                    Budget(allow_relaxed=False, accept="proved"), workdir=root.name)
        st.base = SynthResult()
        st.base.alt = SynthResult()
        for flow in (st.base, st.base.alt):
            flow.ok, flow.area, flow.delay, flow.depth = True, 10, 12, 3
        self.path = Path(root.name)/"autonomous.json"

    def test_abc_selected_group(self):
        log = ("ABC: WireLoad = foo Delay = 10 ps\nABC: Path  1 -- 10 : 2 1 AND A = 1 Df = 10 ps\n"
               "ABC: WireLoad = foo Delay = 30.12 ps\nABC: Path  1 -- 63 : 2 3 NOR2_X1  A = 0.80  Df = 30.1 ps\n")
        self.assertEqual(path_gates(log, 30.12), [["NOR2_X1", 3, 30.1]])
        self.assertEqual(path_gates(log, 11), [])

    def test_line_edits(self):
        _, variants = _step(request(), {"original":SRC}, 1)
        self.assertEqual(variants, ["module top(input a, output y);\nassign y = ~a;\nendmodule\n"])
        for bad in [dict(start=True), dict(start=1), dict(end=5), dict(source="unknown"),
                    dict(replacements=["a","b"]), dict(replacements=["$finish;"]),
                    dict(replacements=["(* keep *) wire a;"]), dict(replacements=["\x60include foo"]),
                    dict(replacements=["initial begin end"]), dict(replacements=["/*"])]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _step(request(**bad), {"original":SRC}, 1)

    def test_feedback_repair_and_stop(self):
        st = self.state
        st.llm.chat = Mock(side_effect=[request(), request(source="c01", end=2),
                                        request(action="stop", replacements=[])])
        def evaluate(s):
            c, = s.pending
            s.pending = []
            c.status, c.problem = "fail-sim", "expected 1, got 0"
            c.feedback = {"category":"verification_rejected"}
        run(st, self.fail, evaluate)
        data = json.loads(st.llm.chat.call_args_list[1].args[0][1]["content"])
        self.assertIn("~a", data["sources"]["c01"])
        self.assertIn("expected 1", data["history"][0]["outcomes"][0]["diagnostic"])
        self.assertEqual(st.candidates[1].parent, "c01")
        self.assertIsNone(st.best)
        self.assertEqual(json.loads(self.path.read_text())["steps"][-1]["action"], "stop")

    def test_loop_hint(self):
        with self.assertRaisesRegex(ValueError, "leave the loop header"):
            _step(request(replacements=["for (i=0;i<10;i=i+1) y=a;"]), {"original":SRC}, 1)

    def test_bad_response_bounded_and_charged(self):
        st = self.state
        def bad(*args, **kwargs):
            st.usage.add(dict(status="tool_protocol_error", estimated_cost=0.002))
            raise LLMError("truncated")
        st.llm.chat = Mock(side_effect=bad)
        run(st, self.fail, self.fail)
        steps = json.loads(self.path.read_text())["steps"]
        self.assertEqual([s["usage"][0]["estimated_cost"] for s in steps], [0.002]*3)
        self.assertFalse(st.candidates)

    def test_transport_failure_retains_rule_winner(self):
        st = self.state
        st.cfg.decision_policy = "agent-hybrid"
        st.llm.chat = Mock(side_effect=LLMError("timeout"))
        def seed(s):
            for _ in range(13):
                s.pending.append(s.new_cand("rule"))
        def evaluate(s):
            s.best = s.pending[0]
            s.best.text, s.best.synth = SRC, s.base
            for c in s.pending:
                c.feedback = {}
            s.pending = []
        run(st, seed, evaluate)
        self.assertEqual(len(st.candidates), 6)
        self.assertIs(st.best, st.candidates[0])
        self.assertEqual(st.llm.chat.call_count, 1)
        self.assertEqual(json.loads(self.path.read_text())["steps"][-1]["action"], "api-error")

    def test_strict_only(self):
        self.state.budget.allow_relaxed = True
        with self.assertRaises(ValueError):
            run(self.state, self.fail, self.fail)

    def test_replay_width(self):
        self.assertEqual(set_width("parameter DATA_WIDTH = 8,", 32), "parameter DATA_WIDTH = 32,")
        with self.assertRaises(ValueError):
            set_width("parameter DATA_WIDTH = 8*P,", 32)
