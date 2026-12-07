// The AtariVox's serial input (docs/ATARIVOX.md): what the SpeakJet does with
// the bytes a game sends on port 2's UP pin, before its speech engine sees
// them.
//
// - 8N1, not inverted, about 19,200 baud: a bit every 744 clk_sys, as the
//   AtariVox drivers send them (62 CPU cycles on the 2600; 7800basic's loop
//   comes out the same). The start bit is checked half a bit in; each data
//   bit is sampled in its middle; a missing stop bit drops the byte.
// - A command's argument: the byte after Volume, Speed, Pitch, Bend, the
//   ports, Repeat, the EEPROM calls and Delay (20-26, 28-30) is a value and
//   goes to the buffer whatever it is, 92 included (Pitch 92 is not an
//   escape), as Andrew Davie's SpeakJet library (sj_write_byte) takes it.
// - Serial control mode (the SpeakJet manual's SCP), as the library's
//   scp_byte: a backslash ($5C) starts an escape. A digit after it names a
//   node: "\0" (the AtariVox's) enters the mode, another digit leaves it or
//   keeps the chip out. Any other character after it leaves the mode, or,
//   outside it, goes on to the buffer (Star Raiders (7800) sends "\V": the
//   V goes on, a code that does nothing). Inside the mode: digits build a
//   number (A-F count as digits and add nothing), and the letter after it
//   acts: H the memory type, J the address, N writes the register (type 0,
//   address 7, the master volume: vol_set, the volume at once), R clears the
//   buffer (clear_set: what is playing plays on), S holds the voice after
//   the sound playing (hold), T lets it go, W powers on (abort_set and
//   power_set: buffer, voice and controls reset; the mode left), X leaves;
//   V says "Ready" (ready_set: the manual's, heard from Stratovox's "\0RVX"
//   on a real AtariVox; the library leaves it out). The other registers
//   (the SCP's own tones) are not kept. None of it reaches the buffer.
// - The 64-byte buffer; DOWN reads low ("buffer half full") from 32 bytes,
//   and a game sends only while it is high.
//
// Save states (docs/SAVESTATE.md): every register but the FIFO's read
// register is in the scan chain (ss_si in, ss_so out): {sync, cnt, bitn, sh,
// got, got_byte}, {abort_set, ready_set, clear_set, power_set, vol_set, scp,
// esc, arg, hold, mt0, ma7, sval, vol}, {wp, rp, count}; 79 bits. A save
// waits for `idle` (no byte coming in, none held, the FIFO empty), so the FIFO's contents and read register need not be saved. While
// ss_en is high the registers shift; while ss_frz is high they hold, and
// the FIFO takes no write.
//
// MIT licence, as the rest of the Pocket port's own code.

module avox_rx #(
	parameter int BIT_CLKS = 744
) (
	input  logic       ss_en,           // save states: shift the chain
	input  logic       ss_frz,          // hold every register
	input  logic       ss_si,
	output logic       ss_so,
	output logic       idle,            // nothing received or held: a save may freeze
	input  logic       clk,
	input  logic       reset,
	input  logic       line,            // port 2 UP as the console drives it (1 idle)

	output logic       abort_set,       // pulses
	output logic       ready_set,
	output logic       clear_set,
	output logic       power_set,
	output logic       vol_set,
	output logic [6:0] vol,             // the volume vol_set gives
	output logic       hold,            // S..T: no new sound starts

	input  logic       pop,
	output logic [7:0] q,
	output logic [6:0] count_o,         // bytes in the FIFO
	input  logic [5:0] peek,            // a byte further on: peek_q is the FIFO's byte peek
	output logic [7:0] peek_q,          //   (0 the oldest), peek_valid whether there is one;
	output logic       peek_valid,      //   both as of the clock before
	output logic       nonempty,
	output logic       half_full
);

	// ---------------------------------------------------------------- UART
	/* verilator lint_off PROCASSINIT */  // power-up values (DEVELOPING.md, "Power-up values")
	logic [1:0]  sync = 2'b11;
	logic [10:0] cnt = 11'd0;
	logic [3:0]  bitn = 4'd0;           // 0 idle, 1 start, 2-9 data, 10 stop
	logic [7:0]  sh = 8'd0;
	logic        got = 1'b0;
	logic [7:0]  got_byte = 8'd0;
	/* verilator lint_on PROCASSINIT */

	wire [3:0] ss_c;
	assign ss_c[0] = ss_si;
	always_ff @(posedge clk) if (ss_en)
		{sync, cnt, bitn, sh, got, got_byte} <= {ss_c[0], sync, cnt, bitn, sh, got, got_byte[7:1]};
	else if (!ss_frz) begin
		sync <= {sync[0], line};
		got  <= 1'b0;
		if (reset) begin
			bitn <= 4'd0;
		end else if (bitn == 4'd0) begin
			if (sync == 2'b10) begin                     // falling edge: a start bit
				bitn <= 4'd1;
				cnt  <= 11'(BIT_CLKS / 2 - 1);
			end
		end else if (cnt != 11'd0) begin
			cnt <= cnt - 11'd1;
		end else begin
			cnt <= 11'(BIT_CLKS - 1);
			case (bitn)
				4'd1:  bitn <= sync[1] ? 4'd0 : 4'd2;   // a glitch, not a start bit
				4'd10: begin
					bitn <= 4'd0;
					if (sync[1]) begin
						got      <= 1'b1;
						got_byte <= sh;
					end
				end
				default: begin
					sh   <= {sync[1], sh[7:1]};
					bitn <= bitn + 4'd1;
				end
			endcase
		end
	end

	// ---------------------------------------------------------------- serial control mode
	/* verilator lint_off PROCASSINIT */
	logic       scp = 1'b0, esc = 1'b0, arg = 1'b0, mt0 = 1'b1, ma7 = 1'b0;
	logic [7:0] sval = 8'd0;            // the number being built, held at 255
	/* verilator lint_on PROCASSINIT */
	assign ss_c[1] = got_byte[0];
	wire        two   = (got_byte >= 8'd20 && got_byte <= 8'd26) || (got_byte >= 8'd28 && got_byte <= 8'd30);
	wire        digit = (got_byte >= 8'h30 && got_byte <= 8'h39);
	wire        hexd  = digit || (got_byte >= 8'h41 && got_byte <= 8'h46);
	wire [11:0] sv10  = {sval, 3'd0} + {3'd0, sval, 1'b0} + {8'd0, got_byte[3:0]};
	logic push;
	always_comb push = got && (arg || (esc ? (!digit && !scp) : (!scp && got_byte != 8'h5C)));
	always_ff @(posedge clk) if (ss_en)
		{abort_set, ready_set, clear_set, power_set, vol_set, scp, esc, arg, hold, mt0, ma7, sval, vol} <=
			{ss_c[1], abort_set, ready_set, clear_set, power_set, vol_set, scp, esc, arg, hold, mt0, ma7, sval, vol[6:1]};
	else if (!ss_frz) begin
		abort_set <= 1'b0;
		ready_set <= 1'b0;
		clear_set <= 1'b0;
		power_set <= 1'b0;
		vol_set   <= 1'b0;
		if (reset) begin
			scp  <= 1'b0;
			esc  <= 1'b0;
			arg  <= 1'b0;
			hold <= 1'b0;
			mt0  <= 1'b1;
			ma7  <= 1'b0;
			sval <= 8'd0;
		end else if (got) begin
			if (arg)                                     // a command's value
				arg <= 1'b0;
			else if (esc) begin                          // the escape's character
				esc <= 1'b0;
				if (digit) begin                         // a node: "\0" enters, another leaves
					scp  <= (got_byte == 8'h30);
					sval <= 8'd0;
					mt0  <= 1'b1;
					ma7  <= 1'b0;
				end else
					scp <= 1'b0;                         // leaves; outside the mode it went on (push)
			end else if (got_byte == 8'h5C)
				esc <= 1'b1;
			else if (scp) begin
				if (hexd) begin
					if (digit) sval <= (sv10 > 12'd255) ? 8'd255 : sv10[7:0];
				end else begin
					sval <= 8'd0;
					case (got_byte)
						8'h48: mt0 <= (sval == 8'd0);                            // H
						8'h4A: ma7 <= (sval == 8'd7);                            // J
						8'h4E: if (mt0 && ma7) begin                             // N: the master volume
							vol     <= (sval > 8'd127) ? 7'd127 : sval[6:0];
							vol_set <= 1'b1;
						end
						8'h52: clear_set <= 1'b1;                                // R
						8'h53: hold <= 1'b1;                                     // S
						8'h54: hold <= 1'b0;                                     // T
						8'h56: ready_set <= 1'b1;                                // V
						8'h57: begin                                             // W
							scp       <= 1'b0;
							hold      <= 1'b0;
							mt0       <= 1'b1;
							ma7       <= 1'b0;
							abort_set <= 1'b1;
							power_set <= 1'b1;
						end
						8'h58: scp <= 1'b0;                                      // X
						default: ;
					endcase
				end
			end else
				arg <= two;                              // a two-byte command: its value next
		end
	end

	// ---------------------------------------------------------------- FIFO
	// A byte pushed on clock c (with an abort it is already counted from
	// c + 1) is readable from c + 2, which the engine never reaches sooner.
	/* verilator lint_off PROCASSINIT */
	logic [5:0] wp = 6'd0, rp = 6'd0;
	logic [6:0] count = 7'd0;
	/* verilator lint_on PROCASSINIT */
	(* ramstyle = "M10K, no_rw_check" *) logic [7:0] mem [0:63];
	(* ramstyle = "M10K, no_rw_check" *) logic [7:0] mem_p [0:63];   // a copy for the engine's look ahead
	assign ss_c[2] = vol[0];
	always_ff @(posedge clk) if (!(ss_en || ss_frz)) begin
		if (push && count != 7'd64) begin
			mem[wp]   <= got_byte;
			mem_p[wp] <= got_byte;
		end
		q <= mem[rp + (pop ? 6'd1 : 6'd0)];
		peek_q <= mem_p[rp + peek];
		peek_valid <= {1'b0, peek} < count;
	end

	always_ff @(posedge clk) if (ss_en)
		{wp, rp, count} <= {ss_c[2], wp, rp, count[6:1]};
	else if (!ss_frz) begin
		if (reset || abort_set || clear_set) begin
			wp    <= 6'd0;
			rp    <= 6'd0;
			count <= 7'd0;
		end else begin
			if (push && count != 7'd64)
				wp <= wp + 6'd1;
			if (pop && count != 7'd0)
				rp <= rp + 6'd1;
			count <= count + 7'((push && count != 7'd64) ? 1 : 0) - 7'((pop && count != 7'd0) ? 1 : 0);
		end
	end

	assign ss_c[3] = count[0];
	assign ss_so = ss_c[3];
	assign idle = (bitn == 4'd0) && !got && !esc && (count == 7'd0);

	assign count_o   = count;
	assign nonempty  = (count != 7'd0);
	assign half_full = (count >= 7'd32);

endmodule
