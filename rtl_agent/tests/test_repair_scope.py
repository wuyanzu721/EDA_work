import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agent import repair_scope, block_edit
from agent.optimizer import Candidate, _call

class RepairScopeTests(unittest.TestCase):
    original='module dut;\n  FULL = SP ? 0 : 1;\n  SP = SP + 1;\nendmodule\n'
    def setUp(self):
        self.failed=self.original.replace('SP ? 0 : 1','~SP[2]')
        self.parent=Candidate('c01','init');self.parent.text=self.failed
        self.parent.status='fail-sim';self.parent.problem='FULL mismatch for SP=1'
        self.contract=repair_scope.build(self.original,self.failed,self.parent)

    def test_actual_delta_survives_changed_expression_category(self):
        self.assertEqual(self.contract['failed_fragment'],'  FULL = ~SP[2];\n')
        self.assertEqual(self.contract['original_fragment'],'  FULL = SP ? 0 : 1;\n')
        self.assertIn('FULL mismatch',repair_scope.prompt(self.contract))

    def test_revert_allowed_but_not_claimed_as_gain(self):
        repair_scope.validate(self.failed,self.original,self.contract)

    def test_unrelated_edit_in_same_block_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'outside'):
            repair_scope.validate(self.failed,self.failed.replace('SP + 1','SP + 2'),self.contract)

    def test_repair_plus_extra_change_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'outside'):
            repair_scope.validate(self.failed,self.original.replace('SP + 1','SP + 2'),self.contract)

    def test_noop_and_stale_revision_rejected(self):
        with self.assertRaisesRegex(ValueError,'unchanged'):
            repair_scope.validate(self.failed,self.failed,self.contract)
        with self.assertRaisesRegex(ValueError,'revision'):
            repair_scope.validate(self.failed+' ',self.original,self.contract)

    def test_cross_block_delta_is_not_silently_retargeted(self):
        original='module dut;\nassign a=x+y;\n\nassign b=z+w;\nendmodule\n'
        with self.assertRaisesRegex(ValueError,'unsupported'):
            repair_scope.build(original,original.replace('x+y','x-y').replace('z+w','z-w'),self.parent)

    def test_extra_blank_line_does_not_expand_repair_scope(self):
        original='module dut;\nassign a=x+y;\n\nassign b=z+w;\nendmodule\n'
        failed=original.replace('x+y','x-y').replace('\n\n','\n\n\n')
        contract=repair_scope.build(original,failed,self.parent)
        self.assertEqual(contract['failed_fragment'],'assign a=x-y;\n')
        repair_scope.validate(failed,failed.replace('x-y','x+y'),contract)

    def test_optimizer_restricts_tool_and_rejects_outside_edit(self):
        calls=[]
        def chat(messages,**kwargs):
            calls.append((messages,kwargs))
            b=next(b for b in block_edit.blocks(self.failed) if b['id']==self.contract['block_id'])
            return json.dumps({'hypothesis':'wrong location','block_id':b['id'],
                               'replace':b['text'].replace('SP + 1','SP + 2')})
        with tempfile.TemporaryDirectory() as root:
            c=Candidate('c02','repair(c01)',parent='c01')
            st=NS(cfg=NS(rewrite_mode='blocks-tool',llm_max_tokens=1024,evidence_guidance=True,
                         guidance_mode='scoped',structured_feedback=False),src=self.original,
                  top='dut',budget=NS(metric='full'),base=NS(ok=True,describe=lambda:'baseline'),
                  candidates=[self.parent,c],outdir=root,llm=NS(chat=chat))
            _call(st,c,False)
            enum=calls[0][1]['tool']['function']['parameters']['properties']['block_id']['enum']
            self.assertEqual(enum,[self.contract['block_id']])
            self.assertEqual(c.status,'format');self.assertIsNone(c.text)
            self.assertFalse(c.patch['applied'])
            self.assertTrue(Path(root,'candidates/c02.json').exists())

if __name__=='__main__':unittest.main()
