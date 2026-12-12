`timescale 1ns/1ps
module tb;
  reg clk=0, rst=0, sign=0, opn_valid=0, res_ready=0;
  reg [7:0] dividend=0, divisor=0;
  wire res_valid;
  wire [15:0] result;
  verified_radix2_div dut(clk,rst,dividend,divisor,sign,opn_valid,res_valid,res_ready,result);
  always #5 clk=~clk;
  integer k;
  initial begin
    $dumpfile("__VCD__");
    $dumpvars(1,dut);
    for (k=0;k<2048;k=k+1) begin
      @(negedge clk); #1;
      rst=(k%137==1);
      opn_valid=(k%19<13);
      res_ready=(k%19>14);
      dividend=k*59;
      divisor=k*13;
      sign=k[1];
      case ((k/19)%12)
        0: divisor=0;
        1: divisor=8'h80;
        2: divisor=8'hff;
        3: begin divisor=8'h80;sign=1'bx;end
        4: divisor=8'b1xz00001;
        5: divisor='z;
        6: begin dividend=8'h80;divisor=1;end
        7: begin dividend=8'h80;divisor=8'hff;sign=1;end
        8: res_ready=0;
        9: begin divisor=0;sign=1'bz;end
      endcase
    end
    #20;$finish;
  end
endmodule
