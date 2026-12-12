import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agent import guidance
from agent.optimizer import Candidate,_call


class GuidanceTests(unittest.TestCase):
    def base(self):
        return NS(ok=True,area=20,delay=100,seq_area=10,cells={'DFF_X1':2,'INV_X1':4},ltp_path=['in','out'],
                  alt=None,describe=lambda:'area 20 delay 100')

    def test_measured_contributions_not_source_attribution(self):
        data=guidance.build('module x;\nassign z=a+b;\nendmodule',self.base(),NS(is_sequential=False),
                            {'DFF_X1':{'area':5},'INV_X1':{'area':.5}})
        self.assertEqual(data['measured_original_baseline']['register_area_share'],.5)
        self.assertEqual(data['measured_original_baseline']['largest_mapped_area_contributions'][0]['area'],10)
        self.assertIn('NOT proven',data['timing_limit'])

    def test_commutative_repetition_is_a_hypothesis_not_a_proof(self):
        src='module x;\nassign z=a+b;\nassign q=b+a;\nendmodule'
        cards=guidance.build(src,self.base(),NS(is_sequential=False),{})['hypotheses']
        card=next(c for c in cards if c['kind']=='repeated_expression')
        self.assertEqual([x['line'] for x in card['source_evidence']],[2,3])
        self.assertIn('not proof',card['risk_and_limits'])

    def test_concat_carry_and_state_hazards_are_recognized(self):
        src="module x;\n{carry, sum} <= a + b + ci;\nptr = ptr - 1;\ndataOut = 4'hx;\nendmodule"
        data=guidance.build(src,self.base(),NS(is_sequential=True),{})
        self.assertEqual(data['hypotheses'][0]['kind'],'carry_chain')
        self.assertTrue(any('Blocking assignments' in v for v in data['semantic_risks']))
        self.assertTrue(any('X/Z' in v for v in data['semantic_risks']))

    def test_repair_retains_hypothesis_and_completed_history_only(self):
        src='module x;\nassign z=a+b+ci;\nassign q=a?b:c;\nendmodule'
        old=Candidate('c01','init');old.status='fail-sim';old.plan='test carry';old.problem='counterexample'
        old.guidance={'selected':{'kind':'carry_chain'}}
        child=Candidate('c02','repair',parent='c01')
        new=Candidate('c03','init')
        data=guidance.prepare(src,self.base(),NS(is_sequential=False),{},child,[old,child,new])
        self.assertEqual(data['selected']['kind'],'carry_chain')
        self.assertEqual(len(data['previous_attempts']),1)
        self.assertEqual(data['previous_attempts'][0]['hypothesis'],'test carry')

    def test_integration_keeps_one_call_and_frozen_tool(self):
        src='module x;\nassign z=a+b;\nendmodule'
        with tempfile.TemporaryDirectory() as out:
            c=Candidate('c01','init');mock=Mock(return_value='{}')
            st=NS(cfg=NS(rewrite_mode='blocks-tool',evidence_guidance=True,lib_file='unused',
                         structured_feedback=False,llm_max_tokens=100),src=src,base=self.base(),info=NS(is_sequential=False),
                  top='x',budget=NS(metric='full'),candidates=[c],outdir=out,llm=NS(chat=mock))
            with patch('agent.synth.liberty_cells',return_value={}):_call(st,c,False)
            self.assertEqual(mock.call_count,1)
            self.assertEqual(mock.call_args.kwargs['tool']['function']['name'],'submit_edit')
            self.assertIn('block_id',mock.call_args.kwargs['tool']['function']['parameters']['properties'])
            self.assertIn('Evidence-guided task',c.messages[-1]['content'])
            self.assertIsNotNone(c.to_dict()['guidance'])
