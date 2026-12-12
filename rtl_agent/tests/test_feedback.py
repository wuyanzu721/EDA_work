"""Feedback integration and request accounting, no paid API calls."""
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent.llm import LLMClient, LLMError
from agent.optimizer import Candidate, _call
from agent.feedback import candidate_feedback, context


class FeedbackTests(unittest.TestCase):
    def cfg(self, **changes):
        d = dict(llm_key="test-secret", llm_base="https://api.deepseek.com", llm_model="test",
                 llm_timeout=1, llm_max_tokens=10, llm_max_attempts=2,
                 llm_prices={"input": 2, "cached": 1, "output": 4}, llm_currency="CNY")
        d.update(changes)
        return NS(**d)

    def response(self, content="module dut; endmodule"):
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": content},
                                                   "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                                               "prompt_cache_hit_tokens": 60}}).encode())

    def test_retry_limit_unknown_cost_and_redaction(self):
        with tempfile.TemporaryDirectory() as root:
            client = LLMClient(self.cfg(), trace_dir=root)
            with patch("agent.llm.urllib.request.urlopen", side_effect=TimeoutError("test-secret")) as send, \
                    patch("agent.llm.time.sleep"):
                with self.assertRaises(LLMError) as error:
                    client.chat([], tag="c01_test")
            self.assertEqual(send.call_count, 2)
            d = json.loads(Path(root, "usage.json").read_text())
            self.assertEqual(d["logical_calls"], 1)
            self.assertFalse(d["cost_complete"])
            self.assertNotIn("test-secret", str(error.exception) + json.dumps(d))

    def test_cost_cached_tokens_and_empty_retry_are_recorded(self):
        client = LLMClient(self.cfg())
        with patch("agent.llm.urllib.request.urlopen", side_effect=[self.response(""), self.response()]):
            client.chat([])
        self.assertEqual(len(client.usage.records), 2)
        self.assertAlmostEqual(client.usage.records[0]["estimated_cost"], .00022)
        self.assertEqual(client.usage.total, 240)

    def test_no_prices_means_unknown(self):
        client = LLMClient(self.cfg(llm_prices={}))
        with patch("agent.llm.urllib.request.urlopen", return_value=self.response()):
            client.chat([])
        self.assertIsNone(client.usage.records[0]["estimated_cost"])

    def test_json_output_is_opt_in_and_empty_responses_stay_bounded(self):
        for enabled in (False, True):
            client = LLMClient(self.cfg(llm_max_attempts=1))
            with patch("agent.llm.urllib.request.urlopen", return_value=self.response('   ')) as send:
                with self.assertRaises(LLMError):
                    client.chat([], json_output=enabled)
            payload=json.loads(send.call_args.args[0].data)
            self.assertEqual(payload.get('response_format'), {'type':'json_object'} if enabled else None)
            self.assertEqual(send.call_count,1)
            self.assertEqual(client.usage.total,120)

    def test_json_format_rejection_does_not_silently_downgrade(self):
        client=LLMClient(self.cfg())
        error=urllib.error.HTTPError('url',400,'unsupported',{},io.BytesIO(b'response_format unsupported'))
        with patch('agent.llm.urllib.request.urlopen',side_effect=error) as send:
            with self.assertRaises(LLMError):client.chat([],json_output=True)
        self.assertEqual(send.call_count,1)

    def test_auth_error_is_not_retried(self):
        client = LLMClient(self.cfg())
        error = urllib.error.HTTPError("url", 401, "bad key", {}, io.BytesIO(b"test-secret"))
        with patch("agent.llm.urllib.request.urlopen", side_effect=error) as send:
            with self.assertRaises(LLMError):
                client.chat([])
        self.assertEqual(send.call_count, 1)
        self.assertEqual(client.usage.records[0]["status"], "http_error")

    def test_feedback_reaches_next_request_and_failed_candidate_is_saved(self):
        old = Candidate("c01", "init", strategy="logic")
        old.status, old.problem = "synth-error", "Yosys: missing endmodule"
        new = Candidate("c02", "repair", parent="c01", depth=1)
        new.messages = [{"role": "user", "content": "fix"}]
        with tempfile.TemporaryDirectory() as root:
            cfg = self.cfg()
            st = NS(candidates=[old, new], base=None, outdir=root, cfg=cfg, llm=LLMClient(cfg))
            with patch("agent.llm.urllib.request.urlopen", side_effect=TimeoutError()), patch("agent.llm.time.sleep"):
                _call(st, new, False)
            self.assertIn("synthesis_error", new.messages[-1]["content"])
            d = json.loads(Path(root, "candidates/c02.json").read_text())
            self.assertEqual(d["feedback"]["category"], "api_error")

    def test_bounded_is_not_complete_proof_and_context_is_bounded(self):
        c = Candidate("c01", "init")
        c.status = "fail-formal"
        c.verify = NS(formal=NS(status="bounded"), evidence=lambda: "bounded 10 cycles")
        self.assertEqual(candidate_feedback(c)["category"], "verification_inconclusive")
        rows = json.loads(context([c] * 20, None).split("\n")[-1])
        self.assertEqual(len(rows), 8)


if __name__ == "__main__":
    unittest.main()
