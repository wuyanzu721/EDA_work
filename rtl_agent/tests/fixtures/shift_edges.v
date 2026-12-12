module tb;
reg [7:0] in;
reg [2:0] ctrl;
wire [7:0] out;
barrel_shifter dut(in,ctrl,out);
integer i; reg [31:0] seed=1234;
initial begin
$dumpfile("__VCD__"); $dumpvars(1,dut);
for (i=0;i<15000;i=i+1) begin
seed=seed*1664525+1013904223;
{ctrl,in}=seed[30:20];
if(i%17==1) ctrl[1]=1'bx;
if(i%23==2) in[7]=1'bz;
if(i%29==3) ctrl[0]=1'bz;
#5;
end
$finish; end endmodule