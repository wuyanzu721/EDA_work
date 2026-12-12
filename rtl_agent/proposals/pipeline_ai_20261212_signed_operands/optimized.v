module dut(input clk,rst,en_a,en_b,out_en,ci, input signed [3:0] a,b, output reg [4:0] y, output [3:0] tap);
reg signed [4:0] s0,s1;
assign tap = 4'd0;
always @(posedge clk, negedge rst) begin
if (!rst) begin
s0 <= 5'd0;
s1 <= 5'd0;
y <= 'd0;
end else begin
s0 <= $signed(a) + $signed(b);
s1 <= s0;
if (out_en) y <= $signed(s1) + $signed({1'b0,ci});
end
end
endmodule
