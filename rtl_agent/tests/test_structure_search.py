"""Bounded proposal search, source boundaries and independent HDL checks."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.structure_search import candidates
from agent.verilog_utils import detect_top


DIFF = """module dut(input [4:0] first, second, input [2:0] bias,
                     output [5:0] hi, output [2:0] lo);
  assign hi = first - bias;
  assign lo = second - bias;
endmodule
"""
DETECT = """module dut #(parameter WIDTH=13)(input [WIDTH-1:0] sample, output reg empty);
  always @(*) begin
    if (sample[WIDTH-1:0] == 0) empty = 1;
    else empty = 0;
  end
endmodule
"""


class SearchTests(unittest.TestCase):
    def test_stable_budget_and_groups(self):
        self.assertEqual(len(list(candidates(DIFF, 'dut'))), 3)
        self.assertEqual(list(candidates(DIFF.replace('second - bias', 'second - first'), 'dut')), [])
        src = (ROOT / 'cases/public/case4/rtl.v').read_text()
        full = list(candidates(src, detect_top(src)))
        self.assertGreater(len(full), 8)
        self.assertLessEqual(len(full), 64)
        self.assertEqual(len(set(text for _, text in full)), len(full))
        self.assertEqual(list(candidates(src, detect_top(src), limit=4)), full[:4])
        self.assertFalse(list(candidates(src, detect_top(src), limit=0)))
        self.assertTrue(all('b_nonzero' in text and 'initial_gt' in text for _, text in full))

    def test_unsupported_and_false_positives(self):
        for src in (DIFF.replace('input [4:0]', 'input signed [4:0]'),
                    DIFF + 'module extra; endmodule', DIFF.replace('assign lo', '// assign lo'),
                    DIFF.replace('first - bias', 'first - bias + 1'),
                    DETECT.replace('== 0', '=== 0'), DETECT.replace('== 0', '== 1'),
                    DETECT.replace('== 0', '== 0 || sample[1]'),
                    DETECT.replace('@(*)', '@(posedge sample[0])')):
            self.assertFalse(list(candidates(src, 'dut')), src)

    def test_narrowing_cast_is_not_removed(self):
        src = (ROOT / 'cases/public/case4/rtl.v').read_text()
        bad = src.replace("9'($unsigned(b_reg))", "7'($unsigned(b_reg))")
        self.assertFalse(list(candidates(bad, detect_top(bad))))

    def test_public_matches_and_renaming(self):
        for idx in range(1, 9):
            src = (ROOT / f'cases/public/case{idx}/rtl.v').read_text()
            top = detect_top(src)
            generated = list(candidates(src, top))
            self.assertEqual(bool(generated), idx in (3, 4), idx)
            if generated:
                renamed = src.replace(top, 'other').replace('candidate', 'stage').replace('res', 'partial')
                self.assertEqual([n for n, _ in generated], [n for n, _ in candidates(renamed, 'other')])


@unittest.skipUnless(shutil.which('iverilog') and shutil.which('vvp'), 'needs Icarus')
class HDLTests(unittest.TestCase):
    def simulate(self, src, ports, body):
        # All proposals share the same stimuli. Compare with case inequality.
        rtl = [src.replace('module dut', 'module gold')]
        checks = []
        for i, (_, text) in enumerate(candidates(src, 'dut')):
            rtl.append(text.replace('module dut', f'module gate{i}'))
            checks.append(ports.replace('GATE', f'gate{i}').replace('IDX', str(i)))
        self.assertTrue(checks)
        rtl.append(body.replace('INSTANCES', '\n'.join(checks)))
        with tempfile.TemporaryDirectory() as td:
            Path(td, 'design.v').write_text('\n'.join(rtl))
            subprocess.run(['iverilog', '-g2012', '-s', 'tb', '-o', 'sim', 'design.v'],
                           check=True, cwd=td, timeout=15)
            r = subprocess.run(['vvp', 'sim'], cwd=td, text=True, capture_output=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('PASS', r.stdout)

    def test_shared_operand_and_mixed_output_widths(self):
        self.simulate(DIFF, """
            wire [5:0] aIDX; wire [2:0] bIDX;
            GATE uIDX(x, y, z, aIDX, bIDX);
            always @(tick) if (aIDX !== a || bIDX !== b) $fatal(1,"bad subtraction");
        """, """module tb;
            reg [4:0] x,y; reg [2:0] z; reg tick;
            integer i; wire [5:0] a; wire [2:0] b;
            gold g(x,y,z,a,b);
            INSTANCES
            initial begin
              tick=0;
              for(i=0;i<8192;i=i+1) begin {x,y,z}=i; #1; tick=~tick; #1; end
              x=5'bx0000; y=5'bz0000; z=3; #1; tick=~tick; #1;
              z=3'b0z1; #1; tick=~tick; #1;
              $display("PASS"); $finish;
            end
        endmodule""")

    def test_grouped_zero_with_parameter_override_and_unknowns(self):
        self.simulate(DETECT, """
            wire aIDX;
            GATE #(.WIDTH(5)) uIDX(x, aIDX);
            always @(tick) if (aIDX !== a) $fatal(1,"bad zero test");
        """, """module tb;
            reg [4:0] x; reg tick; reg [3:0] symbols;
            integer i,j; wire a;
            gold #(.WIDTH(5)) g(x,a);
            INSTANCES
            initial begin
              tick=0; symbols=4'bzx10;
              for(i=0;i<1024;i=i+1) begin
                for(j=0;j<5;j=j+1) x[j]=symbols[(i>>(2*j)) & 3];
                #1; tick=~tick; #1;
              end
              $display("PASS"); $finish;
            end
        endmodule""")
