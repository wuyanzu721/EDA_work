import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import block_edit
from agent.optimizer import Candidate, _call, _prepare


class BlockEditTests(unittest.TestCase):
    src = 'module x #(parameter N=4)(\ninput [N-1:0] b,\noutput [N-1:0] a\n);\nassign a=b|0;\nendmodule\n'

    def patch(self, src, text, bid=None):
        return block_edit.apply(src, json.dumps({'hypothesis':'identity',
            'block_id':bid or block_edit.blocks(src)[0]['id'], 'replace':text}))[0]

    def test_exact_outside_preservation_and_newline(self):
        self.assertEqual(self.patch(self.src,'assign a=b;'),self.src.replace('assign a=b|0;','assign a=b;'))
        crlf=self.src.replace('\n','\r\n')
        self.assertEqual(self.patch(crlf,'assign a=b;'),crlf.replace('assign a=b|0;','assign a=b;'))

    def test_duplicate_code_has_unambiguous_block_identity(self):
        src='module x;\nassign a=b;\n\nassign a=b;\nendmodule\n'
        bs=block_edit.blocks(src)
        result=self.patch(src,'assign a=c;',bs[1]['id'])
        self.assertEqual(result,'module x;\nassign a=b;\n\nassign a=c;\nendmodule\n')

    def test_stale_unknown_and_cross_module_rejected(self):
        bid=block_edit.blocks(self.src)[0]['id']
        for src,text,key in [(self.src+'\n','assign a=b;',bid),(self.src,'assign a=b;','B999'),
                             (self.src,'endmodule\nmodule z;',bid),(self.src,'`include "x"',bid)]:
            with self.assertRaises(ValueError):self.patch(src,text,key)

    def test_limits_and_schema(self):
        for text in ['a\n'*13,'a'*4001]:
            with self.assertRaises(ValueError):self.patch(self.src,text)
        for obj in [[],{}, {'hypothesis':'x','block_id':1,'replace':'a'}]:
            with self.assertRaises(ValueError):block_edit.apply(self.src,json.dumps(obj))
        # Multiple competing objects must never silently select the first/last patch.
        valid=json.dumps({'hypothesis':'x','block_id':block_edit.blocks(self.src)[0]['id'],'replace':'assign a=b;'})
        with self.assertRaises(ValueError):block_edit.apply(self.src,valid+'\n'+valid)

    def test_all_public_sources_are_bounded_and_identity_roundtrips(self):
        root=Path(__file__).resolve().parents[1]
        for p in (root/'cases/public').glob('case*/rtl.v'):
            src=p.read_text();bs=block_edit.blocks(src)
            self.assertTrue(bs,p)
            self.assertEqual(len(bs),len({b['id'] for b in bs}))
            for b in bs:
                self.assertEqual(self.patch(src,b['text'],b['id']),src)
                self.assertLessEqual(len(b['text'].splitlines()),min(40,max(12,len(src.splitlines())//4)))

    def test_multiline_comments_headers_and_multiple_modules_protected(self):
        src=self.src+'/* comment\ncontinued */\nmodule y;\nassign z=1;\nendmodule'
        texts=[b['text'] for b in block_edit.blocks(src)]
        self.assertEqual(texts,['assign a=b|0;\n','assign z=1;\n'])

    def test_pipeline_records_application_separately_from_verification(self):
        answer=json.dumps({'hypothesis':'identity','block_id':block_edit.blocks(self.src)[0]['id'],
                           'replace':'assign a=b;'})
        for response,valid in [(answer,True),('bad json',False)]:
            with tempfile.TemporaryDirectory() as out:
                c=Candidate('c01','init');cfg=NS(rewrite_mode='blocks',structured_feedback=False,llm_max_tokens=100)
                st=NS(cfg=cfg,src=self.src,base=NS(ok=True,describe=lambda:'area 10'),top='x',budget=NS(metric='full'),
                      candidates=[c],outdir=out,llm=NS(chat=Mock(return_value=response)))
                _call(st,c,False)
                self.assertEqual(c.to_dict()['patch']['applied'],valid)
                if valid:self.assertIn('assign a=b;',c.text)
                else:
                    _prepare(st,c);self.assertEqual(c.status,'format')
