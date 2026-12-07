// Unit test for the AtariVox (src/fpga/core/atarivox): sends bytes on the
// serial line as a game does (one whenever DOWN is high, 8N1 at 744 clocks a
// bit) and logs, by clock (0 = the first clock out of reset):
//   S clk byte     a byte received off the line
//   P clk byte     a byte entering the buffer
//   W clk          serial control W (power on: an abort and the controls reset)
//   C clk / R clk  serial control R (clear) / V ("Ready")
//   V clk vol      a volume written (register 7)
//   H clk 0|1      hold (S..T) as it changes
//   O clk sample   the sample the output FIFO gives up at a tick
// tools/atarivox/vox_check.py checks the events against a model of the
// SpeakJet library's serial handling run on the S bytes, replays them
// through the emulator and compares every O line.
//
//   +bytes=FILE    hex bytes, one per line ("gap N" waits N ms)
//   +ms=N          run N ms after the last byte (default 400)
//   +pal           PAL tick divider
//
// MIT licence, as the rest of the Pocket port's own code.
`timescale 1ns/1ps
module tb_avox;
	logic clk = 0, reset = 1, line = 1, pal = 0;
	always #34.92 clk = ~clk;          // 14.318 MHz

	wire down_n;
	wire signed [15:0] sample;
	atarivox dut (.ss_en(1'b0), .ss_frz(1'b0), .ss_si(1'b0), .ss_so(), .ss_ram(1'b0), .ss_ra(10'd0), .ss_rwe(1'b0), .ss_rd(32'd0), .ss_rq(), .quiet(),
		.clk(clk), .reset(reset), .pal(pal), .line(line), .down_n(down_n), .sample(sample));

	longint cyc = 0;
	integer lf;
	logic tick_d = 0, hold_d = 0;
	always @(posedge clk) begin
		tick_d <= !reset && dut.tick;
		hold_d <= dut.rx.hold;
		if (reset) cyc <= 0;
		else begin
			cyc <= cyc + 1;
			if (dut.rx.got) $fwrite(lf, "S %0d %0d\n", cyc, dut.rx.got_byte);
			if (dut.rx.push && dut.rx.count != 7'd64) $fwrite(lf, "P %0d %0d\n", cyc, dut.rx.got_byte);
			if (dut.rx.abort_set) $fwrite(lf, "%s %0d\n", dut.rx.power_set ? "W" : "A", cyc);
			if (dut.rx.clear_set) $fwrite(lf, "C %0d\n", cyc);
			if (dut.rx.ready_set) $fwrite(lf, "R %0d\n", cyc);
			if (dut.rx.vol_set) $fwrite(lf, "V %0d %0d\n", cyc, dut.rx.vol);
			if (dut.rx.hold != hold_d) $fwrite(lf, "H %0d %0d\n", cyc, dut.rx.hold);
			if (tick_d) $fwrite(lf, "O %0d %0d\n", cyc - 1, dut.engine.sample);
		end
	end

	task automatic send(input [7:0] b);
		integer i;
		while (!down_n) @(posedge clk);
		line = 0; repeat (744) @(posedge clk);
		for (i = 0; i < 8; i++) begin line = b[i]; repeat (744) @(posedge clk); end
		line = 1; repeat (744) @(posedge clk);
	endtask

	initial begin
		string path, w;
		integer f, ms, n, v;
		if (!$value$plusargs("ms=%d", ms)) ms = 400;
		pal = $test$plusargs("pal");
		lf = $fopen("avox.log", "w");
		repeat (10) @(posedge clk);
		reset = 0;
		repeat (20000) @(posedge clk);          // the engine's start-up
		if ($value$plusargs("bytes=%s", path)) begin
			f = $fopen(path, "r");
			while ($fscanf(f, "%s", w) == 1) begin
				if (w == "gap") begin
					n = $fscanf(f, "%d", v);
					repeat (v * 14318) @(posedge clk);
				end else begin
					n = $sscanf(w, "%h", v);
					send(v[7:0]);
				end
			end
			$fclose(f);
		end
		repeat (ms * 14318) @(posedge clk);
		$fclose(lf);
		$finish;
	end
endmodule
