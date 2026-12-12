// Stress all 4^7 control combinations, including unknown case selectors.
module tb;
    reg [23:0] magnitude;
    reg sign_bit, subtract;
    reg [1:0] sticky;
    reg [2:0] mode;
    wire [23:0] rounded;
    wire result_sign, zero;
    fp_rounding dut(magnitude, sign_bit, sticky, mode, subtract, rounded, result_sign, zero);
    integer i, j;
    reg [3:0] alphabet;
    reg [6:0] control;

    initial begin
        $dumpfile("__VCD__");
        $dumpvars(1, dut);
        alphabet = 4'bzx10;
        for (i = 0; i < 16384; i = i + 1) begin
            for (j = 0; j < 7; j = j + 1)
                control[j] = alphabet[(i >> (2*j)) & 3];
            {mode, sticky, sign_bit, subtract} = control;
            magnitude = 0; #2;
            magnitude = 24'hffffff; #2;
            magnitude = 24'h80000x; #2;
            magnitude = 24'hz00001; #2;
        end
        // Exercise each carry length under every binary control word.
        for (i = 0; i < 128; i = i + 1) begin
            {mode, sticky, sign_bit, subtract} = i[6:0];
            for (j = 0; j <= 24; j = j + 1) begin
                magnitude = (25'd1 << j) - 1;
                #2;
            end
        end
        $finish;
    end
endmodule
