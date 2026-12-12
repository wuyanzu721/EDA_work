`timescale 1ns/1ps
module tb;
  reg clk=0, rst_n=1, valid_in=0;
  reg [7:0] data_in=0;
  wire valid_out;
  wire [9:0] data_out;
  verified_accu dut(clk,rst_n,data_in,valid_in,valid_out,data_out);
  always #5 clk=~clk;
  integer k;
  initial begin
    $dumpfile("__VCD__");
    $dumpvars(1,dut);
    for (k=0; k<2048; k=k+1) begin
      @(negedge clk);
      #1;
      rst_n = (k%131 != 3);
      valid_in = (k<128) ? 0 : (k<256) ? 1 : k[2]^k[0];
      data_in = (k<256) ? 255 : (k*239+17);
      if (k>=1024) begin
        case (k%37)
          1: valid_in=1'bx;
          2: valid_in=1'bz;
          4: data_in=8'bzzzz0001;
          7: data_in=8'b1111xxx0;
          12: rst_n=1'bx;
          13: rst_n=0;
        endcase
      end
      if (k%79==27) begin #1;rst_n=0;#1;rst_n=1;end
    end
    #20;$finish;
  end
endmodule
