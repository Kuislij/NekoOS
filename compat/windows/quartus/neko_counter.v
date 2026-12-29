// 50 MHz / (2 * HALF_CYCLES). Change only HALF_CYCLES to 12500 for the second build.
`timescale 1ns/1ps
module neko_counter (
    input wire clk_50,
    output reg pulse_out = 1'b0
);
    localparam integer HALF_CYCLES = 25000;
    localparam integer WIDTH = $clog2(HALF_CYCLES);
    localparam integer LAST = HALF_CYCLES - 1;
    reg [WIDTH-1:0] count = {WIDTH{1'b0}};

    always @(posedge clk_50) begin
        if (count == LAST[WIDTH-1:0]) begin
            count <= {WIDTH{1'b0}};
            pulse_out <= ~pulse_out;
        end else begin
            count <= count + 1'b1;
        end
    end
endmodule
