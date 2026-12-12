"""Connectivity discovery tested on real elaborated RTL, independent of names."""
import copy
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agent.config import Config
from agent.pipeline_discovery import discover
from agent.synth import design_json
from pipeline_boundary_cases import fixtures, render

@unittest.skipUnless(shutil.which('yosys'),'requires Yosys')
class PipelineDiscoveryTests(unittest.TestCase):
    def test_boundary_classification_and_rename(self):
        cfg=Config();cfg.llm_key=''
        with tempfile.TemporaryDirectory() as tmp:
            for case in fixtures():
                with self.subTest(case=case.name):
                    p=Path(tmp)/'input.v';source=render(case,False);p.write_text(source)
                    data,error=design_json(cfg,[str(p)],'dut');self.assertIsNotNone(data,error)
                    module=data['modules']['dut'];r=discover(module)
                    expected=('rejected' if case.name in ('independent_capture','extra_consumer') else
                              'explore' if case.name in ('w1_d1','no_reset','signed_operands') else 'recommended')
                    self.assertEqual(len(r['opportunities']),1)
                    row=r['opportunities'][0];self.assertEqual(row['status'],expected)
                    self.assertEqual(row['estimated_saved_bits'],(case.width-1)*case.delay)
                    if case.name=='nonzero_reset':self.assertTrue(all(s['reset_sum']==3 for s in row['stages']))
                    renamed=copy.deepcopy(module)
                    renamed['cells']={f'c{i}':v for i,v in enumerate(renamed['cells'].values())}
                    renamed['netnames']={f'n{i}':v for i,v in enumerate(renamed['netnames'].values())}
                    r2=discover(renamed)['opportunities'][0]
                    for key in ('status','estimated_saved_bits','matched_delay','operand_widths'):
                        self.assertEqual(row[key],r2[key])
                    self.assertEqual(p.read_text(),source)

    def test_case7_opportunities(self):
        root=Path(__file__).resolve().parents[1]
        cfg=Config();cfg.llm_key=''
        data,error=design_json(cfg,[str(root/'cases/public/case7/rtl.v')],'verified_adder_64bit')
        self.assertIsNotNone(data,error)
        r=discover(data['modules']['verified_adder_64bit'])
        self.assertEqual([x['status'] for x in r['opportunities']],['recommended']*3)
        self.assertEqual(r['nonoverlapping_recommended_saved_bits'],90)

    def test_intermediate_taps_and_mixed_clocks_block_direct_compression(self):
        cfg=Config();cfg.llm_key=''
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'gold.v';p.write_text(render(fixtures()[2],False))
            data,error=design_json(cfg,[str(p)],'dut');self.assertIsNotNone(data,error)
            module=data['modules']['dut']
            row=discover(module)['opportunities'][0]
            reg=row['stages'][-1]['a_register']
            tapped=copy.deepcopy(module)
            tapped['ports']['middle_tap']={'direction':'output','bits':tapped['cells'][reg]['connections']['Q']}
            self.assertEqual(discover(tapped)['opportunities'][0]['status'],'rejected')
            clocked=copy.deepcopy(module)
            clocked['cells'][reg]['connections']['CLK']=[999999]
            self.assertEqual(discover(clocked)['opportunities'][0]['status'],'rejected')

if __name__=='__main__':unittest.main()
