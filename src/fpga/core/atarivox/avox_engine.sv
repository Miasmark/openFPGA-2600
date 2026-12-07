// The AtariVox speech engine (docs/ATARIVOX.md, "The engine"): a small
// processor that runs tools/atarivox/voxsrc.py's program (compiled by
// voxc.py), which both plans each SpeakJet sound and synthesizes the voice.
// Its reference is tools/atarivox/voxeng.py, which this matches clock for
// clock.
//
// Every instruction takes 4 clocks:
//   0  the instruction ROM latches pc
//   1  the instruction is out; the register file latches a and b
//   2  a and b are out: the ALU and multiplier work; the data ROM latches
//      its address, register file copy A the ldm address
//   3  write back, I/O, next pc
// Registers r0-r127 and data words 128-1023 share two block RAM copies (one
// per read port; both written). r0 is never written, so reads 0.
//
// The output FIFO (16 samples) gives up its oldest sample at every tick
// (16,052 Hz), held in `sample`; empty, the last one stays. `in 0` bit 0
// says it has room for two.
//
// Save states (docs/SAVESTATE.md): every register is in the scan chain
// (ss_si in, ss_so out), 511 bits: {st, pc, res, maddr, b_hold, npc,
// f_abort, f_ready, f_clear, f_power, f_vol, hold_r, rng, rng2, peek_r}, the output FIFO's 16 words, {owp,
// orp, ocnt, sample} and the three RAMs' read addresses of the last clock
// the engine ran (a_irom, a_drom, a_rfa, a_rfb). While frozen (ss_en or
// ss_frz high) each RAM reads at that address, so its output register holds
// what it held when the engine stopped, also after a load; the register file
// takes no write but the state port's (ss_ram: the controller's address,
// data and write, both copies alike; ss_rq is copy A's word).
//
// MIT licence, as the rest of the Pocket port's own code.

module avox_engine (
	input  logic        ss_en,             // save states: shift the chain
	input  logic        ss_frz,            // hold every register
	input  logic        ss_si,
	output logic        ss_so,
	input  logic        ss_ram,            // the register file's state port (while frozen)
	input  logic  [9:0] ss_ra,
	input  logic        ss_rwe,
	input  logic [31:0] ss_rd,
	output logic [31:0] ss_rq,
	input  logic        clk,
	input  logic        reset,

	input  logic        tick,              // a sample out of the output FIFO
	input  logic        abort_set,         // status (in 0): set pulses; cleared when read
	input  logic        ready_set,
	input  logic        clear_set,
	input  logic        power_set,
	input  logic        vol_set,
	input  logic  [6:0] vol,               // in 5
	input  logic        hold,              // in 0 bit 4, a clock later

	// the code FIFO: in 1 pops, in 3 counts, in 4 peeks where out 1 says
	input  logic  [7:0] fifo_q,
	input  logic  [6:0] fifo_count,
	output logic        fifo_pop,
	output logic  [5:0] peek,
	input  logic  [7:0] peek_q,
	input  logic        peek_valid,

	output logic signed [15:0] sample      // the sample taken at the last tick
);

	localparam [4:0] OP_ADD = 5'd0, OP_SUB = 5'd1, OP_AND = 5'd2, OP_OR = 5'd3, OP_XOR = 5'd4,
		OP_ADDI = 5'd5, OP_ANDI = 5'd6, OP_ORI = 5'd7, OP_LUI = 5'd8, OP_MUL = 5'd9,
		OP_HI12 = 5'd10, OP_SIN = 5'd11, OP_LDR = 5'd12, OP_LDRS = 5'd13, OP_LDM = 5'd14,
		OP_STM = 5'd15, OP_BEQ = 5'd16, OP_BNE = 5'd17, OP_BLT = 5'd18, OP_BGE = 5'd19,
		OP_BLTU = 5'd20, OP_JAL = 5'd21, OP_JR = 5'd22, OP_IN = 5'd23, OP_OUT = 5'd24,
		OP_MULI = 5'd25;

	/* verilator lint_off PROCASSINIT */  // power-up values (DEVELOPING.md, "Power-up values")
	logic  [1:0] st = 2'd0;
	logic [12:0] pc = 13'd0;
	// the RAMs' read addresses of the last clock the engine ran
	logic [12:0] a_irom = 13'd0;
	logic [14:0] a_drom = 15'd0;
	logic  [9:0] a_rfa = 10'd0, a_rfb = 10'd0;
	/* verilator lint_on PROCASSINIT */
	wire         ss_hold = ss_en || ss_frz;

	// ---------------------------------------------------------------- ROMs
	logic [41:0] ir;
	avox_irom irom (
		.clk  (clk),
		.addr (ss_hold ? a_irom : pc),
		.q    (ir)
	);

	wire  [4:0] op   = ir[41:37];
	wire  [6:0] f_d  = ir[36:30];
	wire  [6:0] f_a  = ir[29:23];
	wire  [6:0] f_b  = ir[22:16];
	wire [15:0] imm  = ir[15:0];
	wire [31:0] simm = {{16{imm[15]}}, imm};

	logic [31:0] ra, rb;              // register file copies A and B
	wire  [31:0] a_plus_imm = ra + simm;

	logic [14:0] drom_addr;
	logic [19:0] drom_q;
	always_comb
		drom_addr = (op == OP_SIN) ? {6'd0, ra[30:22]} : a_plus_imm[14:0];
	avox_drom drom (
		.clk  (clk),
		.addr (ss_hold ? a_drom : drom_addr),
		.q    (drom_q)
	);

	// ---------------------------------------------------------------- registers
	logic  [9:0] wr_addr;
	logic [31:0] wr_data;
	logic        wr_en;
	logic  [9:0] maddr;               // ldm / stm address, from cycle 2

	wire  [9:0] rfa_addr = (st == 2'd3) ? wr_addr : (st == 2'd2) ? a_plus_imm[9:0] : {3'b000, f_a};
	wire  [9:0] rfb_addr = (st == 2'd3) ? wr_addr : {3'b000, f_b};
	wire        rf_we    = (st == 2'd3) && wr_en;

	wire  [9:0] rfa_a  = ss_ram ? ss_ra : ss_hold ? a_rfa : rfa_addr;
	wire  [9:0] rfb_a  = ss_ram ? ss_ra : ss_hold ? a_rfb : rfb_addr;
	wire        rf_w   = ss_ram ? ss_rwe : (rf_we && !ss_hold);
	wire [31:0] rf_d   = ss_ram ? ss_rd : wr_data;
	cache_ram #(.ADDR_WIDTH(10), .DATA_WIDTH(32)) rf_a (
		.clk_i(clk), .addr_i(rfa_a), .wren_i(rf_w), .wdata_i(rf_d), .q_o(ra));
	cache_ram #(.ADDR_WIDTH(10), .DATA_WIDTH(32)) rf_b (
		.clk_i(clk), .addr_i(rfb_a), .wren_i(rf_w), .wdata_i(rf_d), .q_o(rb));
	assign ss_rq = ra;

	// ---------------------------------------------------------------- ALU (cycle 2)
	// muli: the constant is imm, sign-extended when the b field's bit 2 is set; bits 1-0 the shift
	wire        is_muli = (op == OP_MULI);
	wire [26:0] mul_b   = is_muli ? {{11{f_b[2] & imm[15]}}, imm} : rb[26:0];
	wire  [1:0] mul_sh  = is_muli ? f_b[1:0] : imm[1:0];
	/* verilator lint_off UNUSEDSIGNAL */
	wire signed [53:0] prod = $signed(ra[26:0]) * $signed(mul_b);  // no shift selects [53:48]
	/* verilator lint_on UNUSEDSIGNAL */
	logic [31:0] alu;
	always_comb begin
		case (op)
			OP_ADD:  alu = ra + rb;
			OP_SUB:  alu = ra - rb;
			OP_AND:  alu = ra & rb;
			OP_OR:   alu = ra | rb;
			OP_XOR:  alu = ra ^ rb;
			OP_ADDI: alu = a_plus_imm;
			OP_ANDI: alu = ra & {16'd0, imm};
			OP_ORI:  alu = ra | {16'd0, imm};
			OP_LUI:  alu = {imm, 16'd0};
			OP_MUL, OP_MULI:
			         case (mul_sh)
			             2'd0: alu = prod[31:0];
			             2'd1: alu = prod[38:7];
			             2'd2: alu = prod[43:12];
			             default: alu = prod[47:16];
			         endcase
			OP_HI12: alu = {20'd0, ra[31:20]};
			OP_JAL:  alu = {19'd0, pc + 13'd1};
			OP_OUT:  alu = ra;
			default: alu = 32'd0;
		endcase
	end

	wire eq  = (ra == rb);
	wire lt  = ($signed(ra) < $signed(rb));
	wire ltu = (ra < rb);
	logic take;
	always_comb begin
		case (op)
			OP_BEQ:  take = eq;
			OP_BNE:  take = ~eq;
			OP_BLT:  take = lt;
			OP_BGE:  take = ~lt;
			OP_BLTU: take = ltu;
			OP_JAL:  take = 1'b1;
			default: take = 1'b0;
		endcase
	end

	logic [31:0] res;
	logic [12:0] npc;
	logic [31:0] b_hold;               // stm data

	// ---------------------------------------------------------------- I/O
	function automatic [31:0] xs(input [31:0] x);
		logic [31:0] y;
		y = x ^ (x << 13);
		y = y ^ (y >> 17);
		xs = y ^ (y << 5);
	endfunction
	/* verilator lint_off PROCASSINIT */
	logic        f_abort = 1'b0, f_ready = 1'b0, f_clear = 1'b0, f_power = 1'b0, f_vol = 1'b0, hold_r = 1'b0;
	logic [31:0] rng = 32'h2545F491, rng2 = 32'h9E3779B9;
	logic  [5:0] peek_r = 6'd0;
	logic [15:0] ofifo [0:15];
	logic  [3:0] owp = 4'd0, orp = 4'd0;
	logic  [4:0] ocnt = 5'd0;
	/* verilator lint_on PROCASSINIT */
	wire  [31:0] rng_n  = xs(rng);
	wire  [31:0] rng2_n = xs(rng2);
	wire         is_in  = (st == 2'd3) && (op == OP_IN);
	wire         is_out = (st == 2'd3) && (op == OP_OUT);
	wire         rd_st  = is_in && (imm[2:0] == 3'd0);
	assign fifo_pop     = is_in && (imm[2:0] == 3'd1) && (fifo_count != 7'd0);
	assign peek         = peek_r;

	logic [31:0] in_data;
	always_comb begin
		case (imm[2:0])
			3'd0:    in_data = {25'd0, f_vol, f_clear, hold_r, f_ready, f_abort, f_power, ocnt <= 5'd14};
			3'd1:    in_data = {24'd0, (fifo_count != 7'd0) ? fifo_q : 8'd0};
			3'd2:    in_data = {{16{~rng_n[31]}}, ~rng_n[31], rng_n[30:16]};
			3'd3:    in_data = {25'd0, fifo_count};
			3'd4:    in_data = peek_valid ? {24'd0, peek_q} : 32'hFFFFFFFF;
			3'd5:    in_data = {25'd0, vol};
			3'd6:    in_data = {{16{~rng2_n[31]}}, ~rng2_n[31], rng2_n[30:16]};
			default: in_data = 32'd0;
		endcase
	end

	// out 0: the value shifted right one, saturated to 16 bits
	wire [15:0] sat = (!res[31] && res[31:16] != 16'h0000) ? 16'h7FFF :
	                  ( res[31] && res[31:16] != 16'hFFFF) ? 16'h8000 : res[16:1];
	wire        opush = is_out && (imm[0] == 1'b0) && (ocnt != 5'd16);
	wire        opop  = tick && (ocnt != 5'd0);

	// ---------------------------------------------------------------- write back (cycle 3)
	always_comb begin
		wr_en   = 1'b0;
		wr_addr = {3'b000, f_d};
		wr_data = res;
		case (op)
			OP_STM: begin wr_en = (maddr != 10'd0); wr_addr = maddr; wr_data = b_hold; end
			OP_LDM: begin wr_en = (f_d != 7'd0); wr_data = ra; end
			OP_SIN, OP_LDR: begin wr_en = (f_d != 7'd0); wr_data = {12'd0, drom_q}; end
			OP_LDRS: begin wr_en = (f_d != 7'd0); wr_data = {{12{drom_q[19]}}, drom_q}; end
			OP_IN:   begin wr_en = (f_d != 7'd0); wr_data = in_data; end
			OP_BEQ, OP_BNE, OP_BLT, OP_BGE, OP_BLTU, OP_JR, OP_OUT: wr_en = 1'b0;
			default: wr_en = (f_d != 7'd0);
		endcase
	end

	// the output FIFO's words in chain order
	logic [255:0] ofv;
	always_comb
		for (int i = 0; i < 16; i++)
			ofv[255 - 16 * i -: 16] = ofifo[i];

	wire [255:0] ofv_s = {peek_r[0], ofv[255:1]};   // the FIFO's words shifted one bit along the chain

	always_ff @(posedge clk) if (ss_en) begin
		{st, pc, res, maddr, b_hold, npc, f_abort, f_ready, f_clear, f_power, f_vol, hold_r, rng, rng2, peek_r} <=
			{ss_si, st, pc, res, maddr, b_hold, npc, f_abort, f_ready, f_clear, f_power, f_vol, hold_r, rng, rng2, peek_r[5:1]};
		for (int i = 0; i < 16; i++)
			ofifo[i] <= ofv_s[255 - 16 * i -: 16];
		{owp, orp, ocnt, sample, a_irom, a_drom, a_rfa, a_rfb} <=
			{ofv[0], owp, orp, ocnt, sample, a_irom, a_drom, a_rfa, a_rfb[9:1]};
	end else if (!ss_frz) begin
		a_irom <= pc;
		a_drom <= drom_addr;
		a_rfa  <= rfa_addr;
		a_rfb  <= rfb_addr;
		if (reset) begin
			st      <= 2'd0;
			pc      <= 13'd0;
			f_abort <= 1'b0;
			f_ready <= 1'b0;
			f_clear <= 1'b0;
			f_power <= 1'b0;
			f_vol   <= 1'b0;
			hold_r  <= 1'b0;
			rng     <= 32'h2545F491;
			rng2    <= 32'h9E3779B9;
			peek_r  <= 6'd0;
			owp     <= 4'd0;
			orp     <= 4'd0;
			ocnt    <= 5'd0;
			sample  <= 16'sd0;
		end else begin
			st <= st + 2'd1;
			if (st == 2'd2) begin
				res    <= alu;
				maddr  <= a_plus_imm[9:0];
				b_hold <= rb;
				npc    <= (op == OP_JR) ? ra[12:0] : take ? imm[12:0] : pc + 13'd1;
			end
			if (st == 2'd3) begin
				pc <= npc;
				if (is_in && imm[2:0] == 3'd2) rng  <= rng_n;
				if (is_in && imm[2:0] == 3'd6) rng2 <= rng2_n;
				if (is_out && imm[0] == 1'b1) peek_r <= res[5:0];
			end
			// a tick takes the oldest sample as the FIFO was before this clock's write
			if (opush) begin
				ofifo[owp] <= sat;
				owp <= owp + 4'd1;
			end
			if (opop) begin
				sample <= ofifo[orp];
				orp <= orp + 4'd1;
			end
			ocnt <= ocnt + 5'(opush) - 5'(opop);
			// flags: a read clears them; a set on the same edge wins
			f_abort <= (f_abort & ~rd_st) | abort_set;
			f_ready <= (f_ready & ~rd_st) | ready_set;
			f_clear <= (f_clear & ~rd_st) | clear_set;
			f_power <= (f_power & ~rd_st) | power_set;
			f_vol   <= (f_vol & ~rd_st) | vol_set;
			hold_r  <= hold;
		end
	end

	assign ss_so = a_rfb[0];

endmodule

// The program ROM: 5,120 x 42 bits (voxc.py, sjhw.py --build), as two ROMs:
// words 0-4,095 (vox_irom.mif, 21 M10K as 4,096 x 2) and 4,096-5,119
// (vox_irom_hi.mif, 5 M10K as 1,024 x 10). One 5,120-word altsyncram took
// 39 blocks, and the core has few to spare.
module avox_irom (
	input  logic        clk,
	input  logic [12:0] addr,
	output logic [41:0] q
);
	localparam int WORDS = 5120;
`ifdef ALTERA_RESERVED_QIS
	logic [41:0] q_lo, q_hi;
	/* verilator lint_off PROCASSINIT */
	logic        hi = 1'b0;
	/* verilator lint_on PROCASSINIT */
	always_ff @(posedge clk) hi <= addr[12];
	assign q = hi ? q_hi : q_lo;
	altsyncram #(
		.init_file              ("core/atarivox/vox_irom.mif"),
		.intended_device_family ("Cyclone V"),
		.lpm_type               ("altsyncram"),
		.numwords_a             (4096),
		.maximum_depth          (4096),
		.operation_mode         ("ROM"),
		.outdata_aclr_a         ("NONE"),
		.outdata_reg_a          ("UNREGISTERED"),
		.ram_block_type         ("M10K"),
		.width_a                (42),
		.widthad_a              (12)
	) u_lo (
		.address_a (addr[11:0]),
		.clock0    (clk),
		.q_a       (q_lo)
	);
	altsyncram #(
		.init_file              ("core/atarivox/vox_irom_hi.mif"),
		.intended_device_family ("Cyclone V"),
		.lpm_type               ("altsyncram"),
		.numwords_a             (1024),
		.maximum_depth          (1024),
		.operation_mode         ("ROM"),
		.outdata_aclr_a         ("NONE"),
		.outdata_reg_a          ("UNREGISTERED"),
		.ram_block_type         ("M10K"),
		.width_a                (42),
		.widthad_a              (10)
	) u_hi (
		.address_a (addr[9:0]),
		.clock0    (clk),
		.q_a       (q_hi)
	);
`else
	logic [41:0] mem [0:WORDS-1];
	initial $readmemh("rtl/vox_irom.hex", mem);
	always_ff @(posedge clk) q <= (addr < 13'(WORDS)) ? mem[addr] : 42'd0;
`endif

endmodule

// The data ROM: 20,480 x 20 bits (vox_rom2.py); an address past its end reads 0.
module avox_drom (
	input  logic        clk,
	input  logic [14:0] addr,
	output logic [19:0] q
);
	localparam int WORDS = 20480;
	logic [19:0] rq;
	/* verilator lint_off PROCASSINIT */
	logic        past = 1'b0;
	/* verilator lint_on PROCASSINIT */
	always_ff @(posedge clk) past <= (addr >= 15'(WORDS));
	assign q = past ? 20'd0 : rq;

`ifdef ALTERA_RESERVED_QIS
	altsyncram #(
		.init_file              ("core/atarivox/vox_drom.mif"),
		.intended_device_family ("Cyclone V"),
		.lpm_type               ("altsyncram"),
		.numwords_a             (WORDS),
		.operation_mode         ("ROM"),
		.outdata_aclr_a         ("NONE"),
		.outdata_reg_a          ("UNREGISTERED"),
		.ram_block_type         ("M10K"),
		.width_a                (20),
		.widthad_a              (15)
	) u_rom (
		.address_a (addr),
		.clock0    (clk),
		.q_a       (rq)
	);
`else
	logic [19:0] mem [0:WORDS-1];
	initial $readmemh("rtl/vox_drom.hex", mem);
	always_ff @(posedge clk) rq <= (addr < 15'(WORDS)) ? mem[addr] : 20'd0;
`endif

endmodule
