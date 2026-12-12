import hashlib
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch,Mock
from agent.optimizer import Candidate,_call,_strategies
from agent.pipeline_guidance import prepare,prompt
from agent.config import Config


class PipelineGuidanceTests(unittest.TestCase):
    def test_repair_uses_current_parent_and_keeps_evidence(self):
        parent=Candidate('c01','init');parent.text='updated RTL'
        cand=Candidate('c02','repair',parent='c01');cand.messages=[{'role':'user','content':'repair'}]
        cfg=NS(rewrite_mode='whole',pipeline_guidance=True,structured_feedback=False,llm_max_tokens=100)
        packet={'opportunities':[],'source_sha256':'current'}
        with tempfile.TemporaryDirectory() as tmp:
            st=NS(cfg=cfg,src='original',top='dut',outdir=tmp,candidates=[parent,cand],base=None,llm=Mock())
            st.llm.chat.return_value='response'
            with patch('agent.pipeline_guidance.prepare',return_value=packet) as make:
                _call(st,cand,False)
                make.assert_called_once_with(cfg,'updated RTL','dut')
            self.assertEqual(cand.guidance,packet)
            self.assertIn('explore entries are explicitly allowed',cand.messages[-1]['content'])
            self.assertTrue((Path(tmp)/'candidates/c02.json').exists())

    def test_local_scope_conflict_fails_before_api(self):
        st=NS(cfg=NS(rewrite_mode='blocks-tool',pipeline_guidance=True),llm=Mock())
        with self.assertRaisesRegex(ValueError,'whole mode'):_call(st,Candidate('c01','init'),False)
        st.llm.chat.assert_not_called()

    def test_prioritize_only_when_enabled(self):
        st=NS(cfg=NS(pipeline_guidance=True),info=NS(is_sequential=True),budget=NS(metric='full',n_init=1))
        self.assertEqual(_strategies(st)[0],'pipeline')
        st.cfg.pipeline_guidance=False
        self.assertEqual(_strategies(st)[0],'conservative')

    @unittest.skipUnless(shutil.which('yosys'),'requires Yosys')
    def test_evidence_changes_with_source(self):
        cfg=Config();cfg.llm_key=''
        root=Path(__file__).resolve().parents[1]
        source=(root/'cases/public/case7/rtl.v').read_text()
        r=prepare(cfg,source,'verified_adder_64bit')
        self.assertEqual(r['nonoverlapping_recommended_saved_bits'],90)
        self.assertEqual(r['source_sha256'],hashlib.sha256(source.encode()).hexdigest())
        empty=prepare(cfg,'module dut(input a, output y); assign y=a; endmodule','dut')
        self.assertEqual(empty['opportunities'],[])
        self.assertIn('ordinary optimization remains allowed',prompt(empty))
