"""Parameter overrides, full-word wraparound, and 4-state arithmetic."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent.next_arithmetic import candidates


SOURCE = """module dut #(parameter SIZE = 16)
(input clk, input [SIZE-1:0] a, input [3:0] b, c, output reg [SIZE-1:0] q);
reg [SIZE-1:0] stored = 0, next_value;
integer offset, step;
always @* begin
  step = b;
  next_value = a;
  next_value = next_value + step;
  if (b[0]) next_value = a + (b - c);
end
always @(posedge clk) q <= next_value;
endmodule
"""


class Tests(unittest.TestCase):
    def test_bounds_and_scope(self):
        opts = list(candidates(SOURCE))
        self.assertEqual(len(opts), 6)
        self.assertEqual(list(candidates(SOURCE, limit=2)), opts[:2])
        self.assertFalse(list(candidates(SOURCE, limit=0)))
        for _, text in opts:
            self.assertIn("parameter SIZE = 16", text)
            self.assertIn("always @(posedge clk) q <= next_value;", text)
        for bad in (SOURCE.replace("input [3:", "input signed [3:"), SOURCE + SOURCE,
                    SOURCE.replace("SIZE = 16", "SIZE = D+1"),
                    SOURCE.replace("always @*", "always @(posedge clk)"),
                    SOURCE.replace("= next_value + step;", "= a + step;").replace("b - c", "b - c - b")):
            self.assertFalse(list(candidates(bad)))

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_parameter_and_four_state(self):
        # Compare every generated variant, not just the one selected by ABC.
        choices = list(candidates(SOURCE))
        self.assertTrue(choices)
        modules = [SOURCE]
        checks = []
        for index, (_, src) in enumerate(choices):
            modules.append(src.replace("module dut", f"module trial{index}"))
            checks.append(f"""
    wire [W-1:0] actual{index};
    trial{index} #(.SIZE(W)) opt{index}(clk,a,b,c,actual{index});
    always @(negedge clk) if (actual{index} !== gold)
        $fatal(1, "mismatch W=%0d variant={index} a=%b b=%b c=%b", W,a,b,c);
""")
        body = """
module check_width #(parameter W=4);
    reg clk = 0;
    reg [W-1:0] a;
    reg [3:0] b,c;
    wire [W-1:0] gold;
    dut #(.SIZE(W)) ref_i(clk,a,b,c,gold);
""" + "".join(checks) + """
    integer i,j;
    reg [3:0] alphabet;
    reg [31:0] rng;
    initial begin
        rng=32'h4567; alphabet=4'bzx10;
        for(i=0;i<4096;i=i+1) begin
            rng = 1664525*rng + 1013904223;
            a = {rng,rng}; b=i[3:0]; c=i[7:4];
            if (i%7==0) a = {W{1'b1}};
            if (i%11==0) a = 0;
            if (i%13==0) a[W-1] = 1'bx;
            if (i%17==0) a[0] = 1'bz;
            if (i%19==0) b[3] = 1'bx;
            if (i%23==0) c[0] = 1'bz;
            if (W==4) begin
                for (j=0;j<4;j=j+1) a[j]=alphabet[(i>>(j*2))&3];
                b=i[11:8];
            end
            #1; clk=1; #1; clk=0; #1;
        end
    end
endmodule
module tb;
""" + "".join(f"check_width #({w}) c{w}();\n" for w in (1, 4, 7, 8, 16, 33, 65)) + "endmodule\n"
        with tempfile.TemporaryDirectory() as d:
            Path(d, "all.v").write_text("".join(modules) + body)
            subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", "sim", "all.v"], cwd=d, check=True)
            subprocess.run(["vvp", "sim"], cwd=d, check=True)
