"""Decoder grouping boundaries and independent four-state simulation."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.case_decode import candidates


RTL = """module decoder(input [3:0] sel, input a, b, output reg y);
localparam ALPHA = 4'b0000;
localparam BETA  = 4'b0010;
localparam GAMMA = 4'b1000;
localparam DELTA = 4'b1010;
always @(*) begin
    case (sel)
        ALPHA: y = a;
        BETA: y = b;
        GAMMA: y = a & b;
        DELTA: y = ~a;
        default: y = 1'bx;
    endcase
end
endmodule
"""


class CaseDecodeTests(unittest.TestCase):
    def test_projection_and_limits(self):
        proposals = list(candidates(RTL))
        self.assertEqual(len(proposals), 5)
        self.assertEqual(proposals[:2], list(candidates(RTL, limit=2)))
        self.assertFalse(list(candidates(RTL, limit=0)))
        for _, text in proposals:
            self.assertIn("if (sel[1])", text)
            self.assertIn("if (sel[3])", text)
            self.assertIn("default: y = 1'bx;", text)

    def test_skip_unsupported(self):
        for src in (RTL.replace("4'b1010", "4'b0010"), RTL.replace("4'b1010", "4'b10x0"),
                    RTL.replace("4'b1010", "3'b010"), RTL.replace("input [", "input signed ["),
                    RTL.replace("case (sel)", "casez (sel)"), RTL.replace("localparam", "parameter"),
                    RTL.replace("DELTA: y", "DELTA: z"), RTL.replace("default:", "MORE:"),
                    RTL.replace("always @(*)", "always @(posedge a)"),
                    RTL.replace("ALPHA: y =", "ALPHA: y <="), RTL + "module extra; endmodule"):
            self.assertFalse(list(candidates(src)), src)

    def test_nested_and_arithmetic_unchanged(self):
        src = (ROOT/"cases/public/case2/rtl.v").read_text()
        block = src[src.index("case (round_sticky_bits_i)"):src.index("endcase")+7]
        variants = list(candidates(src))
        self.assertEqual(len(variants), 5)
        for _, text in variants:
            self.assertIn(block, text)
            self.assertTrue(text.endswith(src[src.index("assign abs_rounded_o"):]))

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "Icarus required")
    def test_exhaustive_independent_decoder(self):
        check = """
module tb;
    integer i, j;
    reg [3:0] alphabet, sel;
    reg a,b;
    reg [5:0] stimulus;
    wire ref_y, test_y;
    decoder gold(sel,a,b,ref_y);
    trial candidate(sel,a,b,test_y);
    initial begin
        alphabet = 4'bzx10;
        for (i=0; i<4096; i=i+1) begin
            for (j=0; j<6; j=j+1)
                stimulus[j] = alphabet[(i >> (2*j)) & 3];
            {sel,a,b} = stimulus;
            #1;
            if (ref_y !== test_y) $fatal(1, "decoder mismatch %b",stimulus);
        end
    end
endmodule
"""
        for _, text in candidates(RTL):
            with tempfile.TemporaryDirectory() as d:
                Path(d, "test.v").write_text(RTL + text.replace("module decoder", "module trial") + check)
                subprocess.run(["iverilog", "-g2012", "-o", "sim", "test.v"], cwd=d, check=True)
                subprocess.run(["vvp", "sim"], cwd=d, check=True)
