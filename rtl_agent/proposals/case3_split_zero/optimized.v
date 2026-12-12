module fixed_point_subtractor #(
    parameter Q = 15,
    parameter N = 32
) (
    input [N-1:0] a,
    input [N-1:0] b,
    output [N-1:0] c
);
    // Separate the three low bits from the upper sum for the zero test.
    // Keep the original if/else behavior for X/Z inputs and the truncated sum.
    localparam [N-2:0] HIGH = {(N-1){1'b1}} << 3;
    reg [N-1:0] res;
    reg [N-2:0] total;
    assign c = res;

    always @(a, b) begin
        total = b[N-2:0] + a[N-2:0];
        if (!(a[N-1] ^ b[N-1])) begin
            res[N-2:0] = a[N-2:0] - b[N-2:0];
            res[N-1] = a[N-1];
        end else begin
            res[N-2:0] = total;
            if (a[N-1] == 0 && b[N-1] == 1) begin
                if (a[N-2:0] > b[N-2:0]) res[N-1] = 0;
                else if ((total & HIGH) == 0 && (total & ~HIGH) == 0) res[N-1] = 0;
                else res[N-1] = 1;
            end else if (a[N-2:0] > b[N-2:0]) begin
                if ((total & HIGH) == 0 && (total & ~HIGH) == 0) res[N-1] = 0;
                else res[N-1] = 1;
            end else res[N-1] = 0;
        end
    end
endmodule
