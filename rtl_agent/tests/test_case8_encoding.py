"""Four-state boundary regression for case8's captured divisor representation."""
import shutil
import subprocess
import tempfile
from pathlib import Path
import unittest

@unittest.skipUnless(shutil.which('iverilog') and shutil.which('vvp'),'requires Icarus')
class Case8EncodingTests(unittest.TestCase):
    def test_capture_and_zero_divisor_consumer(self):
        source='''module tb;
reg [7:0] d,r; reg s;
wire [8:0] original=(s & d[7]) ? {1'b1,d} : ~{1'b0,d}+1'b1;
wire [7:0] narrow=(s & d[7]) ? d : ~d+1'b1;
wire [8:0] recovered={|narrow,narrow};
wire [9:0] zero_sum={1'b0,r}+9'd0;
wire [9:0] high_sum={1'b0,r}+9'd256;
wire [9:0] unknown_sum={1'b0,r}+9'bxxxxxxxxx;
wire [9:0] high_unknown_sum={1'b0,r}+9'b1xxxxxxxx;
integer k,j,t;
initial begin
for(k=0;k<262144;k=k+1) begin
 t=k;
 for(j=0;j<8;j=j+1) begin
  case(t%4) 0:d[j]=0;1:d[j]=1;2:d[j]=1'bx;3:d[j]=1'bz;endcase
  t=t/4;
 end
 case(t%4) 0:s=0;1:s=1;2:s=1'bx;3:s=1'bz;endcase
 #1;
 if(original !== recovered)$fatal(1,"capture representation differs");
 if((original[8] === 1'bx) && (narrow !== 8'hxx))$fatal(1,"unexpected partial unknown capture");
end
// For binary captured words, only zero changes when bit8 is forced to 1.
// Unknown high-bit captures have all-unknown low bits; check that case too.
// Its consumer uses bit9 (carry) and bits7:0, not bit8.
for(k=0;k<65536;k=k+1) begin
 t=k;
 for(j=0;j<8;j=j+1) begin
  case(t%4) 0:r[j]=0;1:r[j]=1;2:r[j]=1'bx;3:r[j]=1'bz;endcase
  t=t/4;
 end
 #1;
 if({zero_sum[9],zero_sum[7:0]} !== {high_sum[9],high_sum[7:0]})$fatal(1,"zero case consumer differs");
 if({unknown_sum[9],unknown_sum[7:0]} !== {high_unknown_sum[9],high_unknown_sum[7:0]})$fatal(1,"unknown case consumer differs");
end
$display("PASS capture=262144 consumer=65536");$finish;
end endmodule'''
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/'tb.v').write_text(source)
            c=subprocess.run(['iverilog','-g2012','-s','tb','-o',str(p/'sim'),str(p/'tb.v')],capture_output=True,text=True,timeout=30)
            self.assertEqual(c.returncode,0,c.stderr)
            r=subprocess.run(['vvp',str(p/'sim')],capture_output=True,text=True,timeout=30)
            self.assertEqual(r.returncode,0,r.stdout+r.stderr)
            self.assertIn('PASS capture=262144 consumer=65536',r.stdout)
