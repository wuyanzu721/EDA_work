import json
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agent.comb_edit import blocks,apply

class CombEditTests(unittest.TestCase):
    src='module dut(input a,b, output reg q);\nalways @(a,b) begin\n if(a) begin q=b; end else begin q=0; end\nend\nendmodule'
    def response(self,new):return json.dumps({'block_id':blocks(self.src)[0]['id'],'replace':new,'hypothesis':'test'})
    def test_nested_complete_region_and_preserved_interface(self):
        b=blocks(self.src)[0];self.assertEqual(b['text'].count('begin'),3)
        changed,_=apply(self.src,self.response('always @(a,b) begin q=a&b; end'))
        self.assertEqual(changed.splitlines()[0],self.src.splitlines()[0])
        self.assertTrue(changed.endswith('endmodule'))
    def test_no_clocked_block(self):self.assertFalse(blocks(self.src.replace('@(a,b)','@(posedge a)')))
    def test_stale_id(self):
        with self.assertRaisesRegex(ValueError,'stale'):apply(self.src+' ',self.response(blocks(self.src)[0]['text']))
    def test_escape_header_and_drive_changes_rejected(self):
        for new in ['always @(*) begin q=a; end','always @(a,b) begin a=b; end',
                    'always @(a,b) begin q=a; end\nassign q=b;',
                    'always @(a,b) begin q<=a; end','always @(a,b) begin reg x; q=a; end']:
            with self.subTest(new=new),self.assertRaises(ValueError):apply(self.src,self.response(new))
    def test_unsupported_loop_and_strings(self):
        self.assertFalse(blocks('always @(*) begin for(i=0;i<2;i=i+1) q=a; end'))
        self.assertFalse(blocks('always @(*) begin q="begin"; end'))
    def test_real_case3_has_one_complete_block(self):
        src=(Path(__file__).resolve().parents[1]/'cases/public/case3/rtl.v').read_text()
        self.assertEqual(len(blocks(src)),1)
        self.assertGreater(len(blocks(src)[0]['text'].splitlines()),30)

if __name__=='__main__':unittest.main()
