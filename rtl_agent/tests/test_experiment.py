"""Experiment safety and comparison bookkeeping; no network."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import experiment
from agent.optimizer import Candidate, _call


class ExperimentTests(unittest.TestCase):
    def test_existing_output_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stderr(io.StringIO()):
            p = Path(root, "keep.txt")
            p.write_text("keep")
            with self.assertRaises(SystemExit):
                experiment.main(["offline", "--out", root])
            self.assertEqual(p.read_text(), "keep")

    def test_snapshot_does_not_include_local_config_or_runs(self):
        paths = experiment.source_files()
        self.assertTrue(paths)
        self.assertTrue(all(p.suffix == ".py" and "runs" not in p.parts for p in paths))

    def test_feedback_switch_keeps_original_prompt(self):
        old = Candidate("c01", "init")
        old.status, old.problem = "no-gain", "area worse"
        new = Candidate("c02", "init")
        new.messages = [{"role": "user", "content": "original"}]
        with tempfile.TemporaryDirectory() as root:
            st = NS(cfg=NS(structured_feedback=False, llm_max_tokens=1024), llm=Mock(),
                    candidates=[old, new], base=None, outdir=root)
            _call(st, new, False)
        self.assertEqual(new.messages, [{"role": "user", "content": "original"}])

    def test_comparison_records_different_conditions(self):
        with tempfile.TemporaryDirectory() as root:
            folders = []
            for feedback in ("on", "off"):
                p = Path(root, feedback)
                p.mkdir()
                (p / "manifest.json").write_text(json.dumps({"feedback": feedback}))
                experiment.save_table(p / "summary.csv", [])
                folders.append(str(p))
            out = Path(root, "comparison")
            self.assertEqual(experiment.main(["compare", "--inputs", *folders, "--out", str(out)]), 0)
            d = json.loads((out / "comparison-notes.json").read_text())
            self.assertEqual(d["differing_conditions"], ["feedback"])


if __name__ == "__main__":
    unittest.main()
