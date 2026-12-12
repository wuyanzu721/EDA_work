`timescale 1ns/1ps
module tb;
  reg clk=0, EN=1, Rst=1, RW=0;
  reg [3:0] dataIn=0;
  wire EMPTY, FULL;
  wire [3:0] dataOut;
  LIFObuffer dut(dataIn, RW, EN, Rst, clk, EMPTY, FULL, dataOut);
  always #5 clk=~clk;
  integer i;
  initial begin
    $dumpfile("__VCD__");
    $dumpvars(1,dut);
    for (i=0; i<512; i=i+1) begin
      @(negedge clk);
      #1;
      dataIn=i;
      EN=1;
      Rst=0;
      RW=i[3];
      case (i%64)
        0, 8, 16: Rst=1;
        2: EN=1'bx;
        3: EN=1'bz;
        9: Rst=1'bx;
        10: Rst=1'bz;
        11: RW=1'bx;
        12: RW=1'bz;
        18: dataIn=4'b10xz;
        21, 41: EN=0;
        48: begin EN=0; Rst=1; end
      endcase
    end
    #20; $finish;
  end
endmodule
