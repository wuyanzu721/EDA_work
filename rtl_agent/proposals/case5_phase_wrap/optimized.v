`timescale 1ns/1ns

module verified_accu(
    input               clk         ,
    input               rst_n       ,
    input       [7:0]   data_in     ,
    input               valid_in     ,

    output  reg         valid_out     ,
    output  reg [9:0]   data_out
);
    reg [1:0] count;
    wire ready_add = !valid_out | valid_in;
    wire end_cnt = ready_add && (count == 2'd3);

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            count <= 0;
            data_out <= 0;
            valid_out <= 0;
        end else begin
            if (ready_add) count <= count + 2'd1;
            if (ready_add) begin
                if (count == 0) data_out <= data_in;
                else data_out <= data_out + data_in;
            end
            if (end_cnt) valid_out <= 1;
            else valid_out <= 0;
        end
    end
endmodule
