import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch,Mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agent import expression_edit as edit
from agent.llm import LLMClient,LLMError,single_tool_arguments
from agent.optimizer import Candidate,_call


class ExpressionToolTests(unittest.TestCase):
    src='module x(input a, b, clk, output reg q);\nalways @(posedge clk) begin\n if(a) begin\n  q <= b | 0; // retain this\n end else begin\n  q <= 0;\n end\nend\nendmodule\n'

    def test_offsets_preserve_control_targets_and_assignment_kind(self):
        ss=edit.sites(self.src);self.assertEqual(len(ss),2)
        ans=json.dumps(dict(hypothesis='identity',statement_id=ss[0]['id'],expression='b'))
        text,_=edit.apply(self.src,ans)
        self.assertEqual(text,self.src.replace('b | 0','b'))
        self.assertEqual(ss[0]['op'],'<=')

    def test_decline_macros_comments_loops_and_declarations(self):
        src='module x;\nreg a;\nparameter B = 2;\nfor (i=0; i<2; i=i+1) a=0;\n// q = z;\nassign q = a;\nendmodule'
        self.assertEqual(len(edit.sites(src)),1)
        self.assertEqual(edit.sites('`define X 1\n'+src),[])

    def test_injection_stale_id_and_multiple_statements_rejected(self):
        site=edit.sites(self.src)[0]
        for rhs in ('b; end','b //comment','(b','b = 0','`X','b++','b; q=0','"str"'):
            with self.assertRaises(ValueError):edit.apply(self.src,json.dumps(dict(hypothesis='x',statement_id=site['id'],expression=rhs)))
        with self.assertRaises(ValueError):edit.apply(self.src+'\n',json.dumps(dict(hypothesis='x',statement_id=site['id'],expression='b')))

    def test_public_sources_identity_roundtrip_and_bounded_sites(self):
        root=Path(__file__).resolve().parents[1]
        for p in (root/'cases/public').glob('case*/rtl.v'):
            src=p.read_text();sites=edit.sites(src)
            self.assertTrue(sites,p)
            for site in sites:
                args=json.dumps(dict(hypothesis='unchanged',statement_id=site['id'],expression=site['expression']))
                self.assertEqual(edit.apply(src,args)[0],src)

    def msg(self,args='{"hypothesis":"x"}',name='submit_edit'):
        return {'content':'optional explanation','tool_calls':[{'type':'function','function':{'name':name,'arguments':args}}]}

    def test_tool_ambiguity_not_silently_resolved(self):
        msg=self.msg();self.assertEqual(single_tool_arguments(msg,'submit_edit'),'{"hypothesis":"x"}')
        for bad in [self.msg('{"x":1,"x":2}'),self.msg('{}{}'),self.msg('[]'),self.msg(name='wrong'),
                    {'content':'{}'}, {'tool_calls':msg['tool_calls']*2}]:
            with self.assertRaises(ValueError):single_tool_arguments(bad,'submit_edit')

    def test_transport_tool_body_usage_and_rejection_recorded(self):
        cfg=NS(llm_key='test-key',llm_base='https://api.deepseek.com',llm_model='deepseek-flash',
               llm_max_tokens=100,llm_timeout=1,llm_max_attempts=1,llm_prices={})
        for valid in (True,False):
            msg=self.msg() if valid else {'content':'{"looks":"valid"}'}
            response={'choices':[{'message':msg,'finish_reason':'tool_calls'}],
                      'usage':{'prompt_tokens':20,'completion_tokens':10}}
            c=LLMClient(cfg)
            with patch('agent.llm.urllib.request.urlopen',return_value=io.BytesIO(json.dumps(response).encode())) as send:
                if valid:self.assertEqual(c.chat([],tool=edit.tool(self.src)),'{"hypothesis":"x"}')
                else:
                    with self.assertRaises(LLMError):c.chat([],tool=edit.tool(self.src))
            body=json.loads(send.call_args.args[0].data)
            self.assertEqual(body['tool_choice']['function']['name'],'submit_edit')
            self.assertEqual(c.usage.total,30)
            self.assertEqual(c.usage.records[0]['status'],'success' if valid else 'tool_protocol_error')

    def test_optimizer_integration_uses_tool_and_applies_expression(self):
        site=edit.sites(self.src)[0]
        answer=json.dumps(dict(hypothesis='identity',statement_id=site['id'],expression='b'))
        with tempfile.TemporaryDirectory() as out:
            c=Candidate('c01','init');cfg=NS(rewrite_mode='expressions-tool',structured_feedback=False,llm_max_tokens=100)
            st=NS(cfg=cfg,src=self.src,base=NS(ok=True,describe=lambda:'area 10'),top='x',budget=NS(metric='full'),
                  candidates=[c],outdir=out,llm=NS(chat=Mock(return_value=answer)))
            _call(st,c,False)
            self.assertTrue(c.patch['applied'])
            self.assertEqual(c.text,self.src.replace('b | 0','b'))
            self.assertIn('tool',st.llm.chat.call_args.kwargs)
