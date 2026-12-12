import json
import unittest
import tempfile
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from unittest.mock import Mock
from types import SimpleNamespace as NS
from agent.local_edit import apply, instruction
from agent.optimizer import Candidate, _call, _prepare


class LocalEditTests(unittest.TestCase):
    def test_exact_patch(self):
        s='module x;\nassign a = b + 0;\nendmodule'
        result, plan=apply(s,json.dumps(dict(hypothesis='remove zero',search='assign a = b + 0;',replace='assign a = b;')))
        self.assertEqual(result,'module x;\nassign a = b;\nendmodule')

    def test_ambiguous_and_empty_search_are_rejected(self):
        for old in ('','abc'):
            with self.assertRaises(ValueError):
                apply('abc abc',json.dumps(dict(hypothesis='x',search=old,replace='x')))

    def test_module_rewrite_rejected(self):
        with self.assertRaises(ValueError):
            apply('module x; endmodule',json.dumps(dict(hypothesis='x',search='module x; endmodule',replace='module y; endmodule')))

    def test_failure_specific_routes(self):
        self.assertIn('counterexample',instruction(NS(status='fail-sim')))
        self.assertIn('inconclusive',instruction(NS(status='fail-formal')))
        self.assertIn('syntax',instruction(NS(status='synth-error')))

    def test_pipeline_applies_patch_and_retains_parse_error(self):
        src='module x(input b, output a);\nassign a=b|0;\nendmodule'
        for answer, valid in ((json.dumps(dict(hypothesis='identity',search='assign a=b|0;',replace='assign a=b;')),True), ('bad json',False)):
            with tempfile.TemporaryDirectory() as out:
                c=Candidate('c01','init')
                cfg=NS(rewrite_mode='local',structured_feedback=False,llm_max_tokens=100)
                st=NS(cfg=cfg,src=src,base=NS(ok=True,describe=lambda:'area 10'),top='x',budget=NS(metric='full'),
                      candidates=[c],outdir=out,llm=NS(chat=Mock(return_value=answer)))
                _call(st,c,False)
                if valid:
                    self.assertIn('assign a=b;',c.text)
                    self.assertEqual(c.plan,'identity')
                else:
                    _prepare(st,c)
                    self.assertEqual(c.status,'format')
                    self.assertTrue(c.repairable)
