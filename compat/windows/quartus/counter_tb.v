// Verify four periods including the first transition and every intermediate sample.
`timescale 1ns/1ps
module counter_tb;
    reg clk = 1'b0;
    wire value;
    integer cycle, expected;
    neko_counter dut (.clk_50(clk), .pulse_out(value));

    initial begin
        if (!$value$plusargs("half=%d", expected) || (expected != 25000 && expected != 12500))
            $fatal(1, "Pass +half=25000 or +half=12500");
        if (value !== 1'b0) $fatal(1, "Wrong initial state");
        for (cycle = 1; cycle <= 8 * expected; cycle = cycle + 1) begin
            #10 clk = 1'b1;
            #1;
            if (value !== ((cycle / expected) % 2))
                $fatal(1, "Wrong output at cycle %0d", cycle);
            #9 clk = 1'b0;
        end
        $display("NEKO_COUNTER_PASS half=%0d cycles=%0d hz=%0d", expected, cycle-1, 25000000/expected);
        $finish;
    end
endmodule
