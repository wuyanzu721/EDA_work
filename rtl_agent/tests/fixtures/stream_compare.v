// Co-simulate the pinned reference modules and their optimized copies.
// Vary frame width independently of the transfer width.
module compare_ports #(parameter W=8, parameter L=16, parameter SIDE=0);
    localparam K = W/8;
    reg clk=0, rst=1, valid=0, last=0, ready=0, user_bit=0;
    reg [W-1:0] data=0;
    reg [K-1:0] keep=0;
    reg [7:0] id=0, dest=0, num=1, den=1;
    reg per_frame=0;
    wire src0,src1,v0,v1,l0,l1,u0,u1,done0,done1;
    wire [W-1:0] d0,d1;
    wire [K-1:0] k0,k1;
    wire [7:0] id0,id1,dest0,dest1;
    wire [L-1:0] len0,len1;

    axis_rate_limit #(.DATA_WIDTH(W),.ID_ENABLE(SIDE),.DEST_ENABLE(SIDE)) rate0(
        clk,rst,data,keep,valid,src0,last,id,dest,user_bit,
        d0,k0,v0,ready,l0,id0,dest0,u0,num,den,per_frame);
    trial_rate #(.DATA_WIDTH(W),.ID_ENABLE(SIDE),.DEST_ENABLE(SIDE)) rate1(
        clk,rst,data,keep,valid,src1,last,id,dest,user_bit,
        d1,k1,v1,ready,l1,id1,dest1,u1,num,den,per_frame);
    axis_frame_len #(.DATA_WIDTH(W),.LEN_WIDTH(L)) frame0(
        clk,rst,keep,valid,src0,last,len0,done0);
    trial_len #(.DATA_WIDTH(W),.LEN_WIDTH(L)) frame1(
        clk,rst,keep,valid,src1,last,len1,done1);

    integer i,accepted=0,blocked=0,frames=0,interrupts=0;
    reg [31:0] r=32'h31415926;
    reg advance=1;
    initial begin
        for (i=0;i<6000;i=i+1) begin
            r = 1664525*r + 1013904223;
            rst = (i<3 || i%257==0 || i%521==13);
            if (rst && valid && i>3) interrupts=interrupts+1;
            ready = i<160 || ((i%43)>10 && r[4]);
            if (advance || rst) begin
                valid = !rst && (i<160 || r[7] || r[8]);
                data = {4{r}};
                keep = {K{1'b1}} >> (r[15:8] % K);
                last = i%9==0 || r[6:4]==3;
                id=r[21:14]; dest=r[26:19]; user_bit=r[18];
            end
            case ((i/64)%5)
                0: begin num=1; den=1; end
                1: begin num=1; den=7; end
                2: begin num=7; den=9; end
                3: begin num=0; den=255; end
                4: begin num=254; den=255; end
            endcase
            per_frame = i[8];
            #2;
            advance = !valid || src0;
            if (valid && src0) accepted=accepted+1;
            if (v0 && !ready) blocked=blocked+1;
            clk=1;
            #2;
            if ({src0,v0,l0,u0,d0,k0,id0,dest0,len0,done0} !==
                {src1,v1,l1,u1,d1,k1,id1,dest1,len1,done1})
                $fatal(1,"cycle %0d W=%0d L=%0d",i,W,L);
            if (done0) frames=frames+1;
            clk=0;
            #2;
        end
        if (!accepted || !blocked || !frames || !interrupts) $fatal(1,"insufficient traffic");
        $display("W=%0d L=%0d accepted=%0d blocked=%0d frames=%0d interrupts=%0d",W,L,accepted,blocked,frames,interrupts);
    end
endmodule

module tb;
    compare_ports #(8,4,0) tiny();
    compare_ports #(16,7,1) small_width();
    compare_ports #(32,8,0) medium_width();
    compare_ports #(64,16,1) wide();
    compare_ports #(128,33,1) very_wide();
endmodule
