"""Independent HDL comparisons, including partially unknown operands."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent.logic_search import candidates, counter_candidates
from agent.optimizer import Budget, node_arithmetic

STEP = """module dut(input clk, load, up, input [3:0] d, output reg [3:0] q);
always @(posedge clk) begin
    if (load) q <= d;
    else if (up) q <= q + 1;
    else q <= q - 1'b1;
end
endmodule
"""
LOGIC = """module dut(input a,b,c,d,output x,y,z);
assign x = a ^ b ^ c ^ d;
assign y = c ^ a ^ b;
assign z = !a && b && c && d;
endmodule
"""


def compare(src, changes, body):
    changes = list(changes)
    if not changes:
        raise AssertionError("expected HDL candidates to validate")
    with tempfile.TemporaryDirectory() as d:
        for name, text in changes:
            code = src + text.replace("module dut", "module trial") + body
            Path(d, "combined.v").write_text(code)
            subprocess.run(["iverilog", "-g2012", "-o", "sim", "combined.v"], cwd=d, check=True)
            subprocess.run(["vvp", "sim"], cwd=d, check=True)


class LogicTests(unittest.TestCase):
    def test_only_fallback_after_empty_strict_search(self):
        def run(mode, previous, accept="proved"):
            st = NS(cfg=NS(logic_search=mode), src=LOGIC, top="dut",
                    info=NS(is_sequential=False, ports={}), new_cand=Mock(),
                    budget=Budget(accept=accept, allow_relaxed=False), pending=list(previous))
            node_arithmetic(st)
            return st.new_cand.call_count
        self.assertGreater(run("fallback", []), 0)
        self.assertEqual(run("fallback", [object()]), 0)
        self.assertEqual(run("off", []), 0)
        self.assertEqual(run("all", [], "bounded"), 0)
        self.assertGreater(run("all", [object()]), 0)

    def test_limits_and_pair_reuse(self):
        changes = dict(candidates(LOGIC))
        self.assertIn("shared", changes)
        self.assertEqual(changes["shared"].count("(a ^ b)"), 2)
        self.assertIn("rotate_long", changes)
        self.assertEqual(len(changes), len(set(changes.values())))
        self.assertEqual(len(list(candidates(LOGIC, limit=1))), 1)
        self.assertFalse(list(candidates(LOGIC, limit=0)))
        self.assertEqual(len(list(counter_candidates(STEP))), 3)

    def test_skip_ambiguous_inputs(self):
        for expr in ("x = a ^ b & c", "x = a == b ^ c ^ d", "x = a <= b ^ c ^ d",
                     "x = fn(a ^ b ^ c)", "x = a ^ b[i] ^ c", "x = a ^ /* hi */ b ^ c",
                     "x = a ^ b", "x = a ^ b ^ c + 1"):
            self.assertFalse(list(candidates(f"module dut; assign {expr}; endmodule")), expr)
        for text in (STEP.replace("reg [", "reg signed ["), STEP.replace("3:0", "W-1:0"),
                     STEP.replace("q + 1", "q + 2").replace("q - 1'b1", "q - 2"),
                     STEP + "module other; endmodule", STEP.replace("q <=", "z <=")):
            self.assertFalse(list(counter_candidates(text)), text)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "Icarus required")
    def test_counter_xz_and_wrap(self):
        compare(STEP, counter_candidates(STEP), """
module tb;
    reg clk, load, up;
    reg [3:0] d, alphabet;
    wire [3:0] a,b;
    integer i,j;
    dut ref_i(clk,load,up,d,a);
    trial test_i(clk,load,up,d,b);
    initial begin
        clk = 0;
        alphabet = 4'bzx10;
        for (i=0; i<1024; i=i+1) begin
            up = alphabet[(i>>8)&3];
            for(j=0; j<4; j=j+1) d[j] = alphabet[(i>>(2*j))&3];
            load=1; #1; clk=1; #1; clk=0;
            load=0; #1; clk=1; #1; clk=0;
            if (a !== b) $fatal(1,"d=%b up=%b gold=%b candidate=%b",d,up,a,b);
        end
    end
endmodule
""")

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "Icarus required")
    def test_logic_four_state(self):
        compare(LOGIC, candidates(LOGIC), """
module tb;
    reg [3:0] d, alphabet;
    wire [2:0] a,b;
    integer i,j;
    dut ref_i(d[0],d[1],d[2],d[3],a[0],a[1],a[2]);
    trial test_i(d[0],d[1],d[2],d[3],b[0],b[1],b[2]);
    initial begin
        alphabet = 4'bzx10;
        for (i=0; i<256; i=i+1) begin
            for(j=0; j<4; j=j+1) d[j] = alphabet[(i>>(2*j))&3];
            #1;
            if (a !== b) $fatal(1,"input %b",d);
        end
    end
endmodule
""")
