module dut(input clk,rst,en_a,en_b,out_en,ci, input [3:0] a,b, output reg [4:0] y, output [3:0] tap);
reg [4:0] s0,s1;
assign tap = 4'd0;
always @(posedge clk) begin
s0 <= a + b;
s1 <= s0;
if (out_en) y <= s1 + ci;
end
endmodule
