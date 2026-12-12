"""Real-tool regression of the synthetic precomputed-sum applicability matrix."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pipeline_boundary_cases import fixtures,render,testbench
from agent.config import Config
from agent.synth import analyze
from agent.verify import Verifier
from agent.formal import prove_seq


@unittest.skipUnless(all(shutil.which(t) for t in ('yosys','iverilog','vvp')), 'requires configured HDL tools')
class PipelineBoundaryHDLTests(unittest.TestCase):
    def test_unreset_pipeline_model_regressions(self):
        """Real failed model edits: lost stage and early capture of carry-in."""
        case=next(c for c in fixtures() if c.name=='no_reset')
        cfg=Config();cfg.llm_key=''
        header='module dut(input clk,rst,en_a,en_b,out_en,ci, input [3:0] a,b, output reg [4:0] y, output [3:0] tap);'
        mutants={
            'lost_stage':header+"reg [4:0] s; assign tap=4'd0; always @(posedge clk) begin s<=a+b; if(out_en) y<=s+ci; end endmodule",
            'early_carry':header+"reg [4:0] s0,s1; assign tap=4'd0; always @(posedge clk) begin s0<=a+b+ci; s1<=s0; if(out_en) y<=s1; end endmodule",
        }
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);gold=p/'gold.v';gold.write_text(render(case,False))
            info,error=analyze(cfg,[str(gold)],'dut',gold.read_text());self.assertIsNotNone(info,error)
            v=Verifier(cfg,info,[str(gold)],str(p/'verify'),accept='proved',formal_timeout=15)
            self.assertTrue(v.prepare()[0])
            for name,source in mutants.items():
                with self.subTest(mutation=name):
                    gate=p/(name+'.v');gate.write_text(source)
                    r=v.verify([str(gate)],name)
                    self.assertFalse(r.ok);self.assertEqual(r.stage,'sim')
                    f=prove_seq(cfg,[str(gold)],[str(gate)],'dut',info,str(p/('formal_'+name)),depth=10,timeout=15)
                    self.assertEqual(f.status,'cex',f.to_dict())

    def test_positive_and_negative_matrix(self):
        cfg=Config();cfg.llm_key=''
        with tempfile.TemporaryDirectory(prefix='pipeline_boundary_') as tmp:
            for case in fixtures():
                with self.subTest(case=case.name):
                    p=Path(tmp,case.name);p.mkdir()
                    gold=p/'gold.v';gate=p/'gate.v';tb=p/'directed.v'
                    gold.write_text(render(case,False));gate.write_text(render(case,True));tb.write_text(testbench(case))
                    info,error=analyze(cfg,[str(gold)],'dut',gold.read_text())
                    self.assertIsNotNone(info,error)
                    v=Verifier(cfg,info,[str(gold)],str(p/'verify'),accept='proved',formal_timeout=15,course_tbs=[str(tb)])
                    self.assertTrue(v.prepare()[0],v.gold.error)
                    result=v.verify([str(gate)],'candidate')
                    self.assertEqual(result.ok,case.expected,result.to_dict())
                    if case.expected:
                        self.assertEqual(result.formal.status,'proved')
                    else:
                        # Require a demonstrated behavior mismatch, not tool error/timeout.
                        self.assertEqual(result.stage,'sim')
                        formal=prove_seq(cfg,[str(gold)],[str(gate)],'dut',info,str(p/'formal_negative'),depth=10,timeout=15)
                        self.assertEqual(formal.status,'cex',formal.to_dict())

if __name__=='__main__':unittest.main()
