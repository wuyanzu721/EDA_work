`timescale 1ns/1ps
module tb;
  reg clk=0, rst_n=1, i_en=0;
  reg [63:0] adda=0, addb=0;
  wire [64:0] result;
  wire o_en;
  verified_adder_64bit dut(clk,rst_n,i_en,adda,addb,result,o_en);
  always #5 clk=~clk;
  integer k;
  initial begin
    $dumpfile("__VCD__");
    $dumpvars(1,dut);
    for (k=0;k<1024;k=k+1) begin
      @(negedge clk); #1;
      rst_n=(k%97!=2);
      i_en=(k%17<10);
      adda=64'hffffffffffffffff;
      addb=64'h0000000000000001 << (k%64);
      case (k%31)
        1: addb='1;
        2: begin adda=0;addb=0;end
        4: adda[47:32]='x;
        5: addb[63:48]='z;
        6: i_en=1'bx;
        7: i_en=1'bz;
        11: begin #1;rst_n=0;#1;rst_n=1;end
        20: adda[15:0]=0;
      endcase
    end
    #60;$finish;
  end
endmodule
