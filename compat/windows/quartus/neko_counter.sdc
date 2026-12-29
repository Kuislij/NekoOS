create_clock -name ref50 -period 20.000 [get_ports {clk_50}]
derive_clock_uncertainty
set_output_delay -clock ref50 -max 2.000 [get_ports {pulse_out}]
set_output_delay -clock ref50 -min 0.000 [get_ports {pulse_out}]
