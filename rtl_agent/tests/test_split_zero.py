"""Four-state regression for the split zero check, including narrow overrides."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('iverilog') and shutil.which('vvp'), 'needs Icarus')
class SplitZeroTests(unittest.TestCase):
    def test_four_state_inputs(self):
        gold = (ROOT / 'cases/public/case3/rtl.v').read_text()
        candidate = ROOT / 'proposals/case3_split_zero/optimized.v'
        tb = """
module tb;
    parameter N = 4;
    reg [N-1:0] a, b;
    wire [N-1:0] ref_y, y;
    reg [3:0] symbols;
    integer i, j;
    gold #(.N(N)) original(a,b,ref_y);
    fixed_point_subtractor #(.N(N)) candidate(a,b,y);
    initial begin
        symbols = 4'bzx10;
        for (i=0; i<(1 << (4*N)); i=i+1) begin
            for (j=0; j<N; j=j+1) begin
                a[j] = symbols[(i >> (2*j)) & 3];
                b[j] = symbols[(i >> (2*N+2*j)) & 3];
            end
            #1;
            if (ref_y !== y) $fatal(1, "%b %b: %b != %b", a, b, ref_y, y);
        end
        $display("checked %0d",i);
    end
endmodule
"""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / 'tb.v').write_text(gold.replace('module fixed_point_subtractor', 'module gold') + tb)
            for width in (4, 5):
                with self.subTest(width=width):
                    subprocess.run(['iverilog', '-g2012', '-s', 'tb', f'-Ptb.N={width}', '-o', 'sim',
                                    'tb.v', str(candidate)], cwd=p, check=True, timeout=10)
                    r = subprocess.run(['vvp', 'sim'], cwd=p, text=True, capture_output=True, timeout=45)
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assertIn(f'checked {1 << (4 * width)}', r.stdout)
