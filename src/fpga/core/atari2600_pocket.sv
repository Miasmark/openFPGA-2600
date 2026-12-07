//------------------------------------------------------------------------------
// Atari 7800 for Analogue Pocket - system wrapper
//
// This is the Pocket equivalent of the MiSTer core's Atari7800.sv: it owns
// everything between the MiSTer `Atari7800` system module (rtl/top.sv) and
// the APF plumbing in core_top.v. Where the MiSTer wrapper's logic applies
// unchanged (A78 header parsing, cart size, 2600 detection, RIOT/TIA input
// wiring) it is carried over as-is so behaviour matches MiSTer.
//
// Everything here runs on clk_sys (14.318181 MHz) except the SDRAM
// controller, which runs on clk_sdram (exactly 4 x clk_sys, phase aligned),
// and with POCKET_BUPCHIP the BupChip and its PSRAM controller, on clk_arm
// (exactly 2 x clk_sys, phase aligned; with POCKET_DARIA VCO/18, 38.18 MHz,
// from the same VCO, so 8 clk_arm to 3 clk_sys: pll/pll_core.v). The DARIA
// front end (POCKET_DARIA, daria_fe below) runs on clk_sys, but for one
// clk_arm flop of its guard.
//
// SPDX-License-Identifier: MIT
// Portions derived from the MiSTer Atari7800 core,
// Copyright (c) 2019-2026 Jamie Blanks (MIT).
//------------------------------------------------------------------------------

`default_nettype none

module atari2600_pocket
(
	input  wire        clk_sys,
	input  wire        clk_sdram,
`ifdef POCKET_BUPCHIP
	input  wire        clk_arm,         // the BupChip: 2 x clk_sys, edge aligned; VCO/18 with POCKET_DARIA
`endif
	input  wire        pll_locked,
	input  wire        pll_busy,        // clk_74a: PLL retune (PAL/NTSC) in progress
	input  wire        reset_in,        // host reset / menu reset, clk_sys

	// Download stream (clk_sys, one clk_sys cycle per byte). The 7800 core's
	// 7800 BIOS, HSC firmware and BupChip firmware slots are gone.
	input  wire        cart_download,
	input  wire        arfw_download,   // Supercharger BIOS (2 KiB)
`ifdef POCKET_BUPCHIP
	input  wire        ioctl_wr_any,    // every loader byte, whatever slot flag is up (BupChip)
	input  wire  [2:0] ioctl_hi,        // bits 27:25 of its bridge address (BupChip)
`endif
	input  wire        ioctl_wr,
	input  wire [24:0] ioctl_addr,
	input  wire  [7:0] ioctl_dout,

	// Settings
	input  wire  [1:0] region_setting,  // 0 auto, 1 NTSC, 2 PAL
	input  wire  [1:0] palette_temp,    // 0 warm, 1 cool, 2 hot
	input  wire        stereo_tia,
	input  wire        swap_joysticks,
	input  wire        diff_left_b,     // 1 = B (novice)
	input  wire        diff_right_b,
	input  wire        bw_setting,      // Colour/B&W menu item: 1 = B&W (see bw_mode)
	input  wire        flicker_blend,   // 2600 only
	input  wire        decomb,          // 2600 de-comb
	input  wire        composite,       // composite video (the Palette setting's Composite choices), NTSC
	input  wire  [4:0] bs_override,     // 2600 bankswitching: 0 auto, else MiSTer's mapper number
	input  wire        pause_core,      // Pocket menu open

	// Controllers, MiSTer joystick bit layout:
	//  0 R, 1 L, 2 D, 3 U, 4 Fire1, 5 Fire2, 6 Pause/B&W, 7 Select, 8 Reset
	input  wire [15:0] joy0,
	input  wire [15:0] joy1,
	input  wire [15:0] joy2,             // docked controllers 3 and 4 (paddles 3, 4)
	input  wire [15:0] joy3,
	input  wire [15:0] analog0,          // left stick {y, x}, unsigned, 128 = centre
	input  wire [15:0] analog1,
	input  wire [15:0] analog2,
	input  wire [15:0] analog3,
	input  wire  [2:0] port1_input,      // 0 and 1 joystick, 2 paddles, 3 driving, 4 light gun, 5 dual stick, 6 Booster Grip
	input  wire  [2:0] port2_input,
	input  wire [15:0] analog0r,         // right sticks {y, x}: dual-stick fire
	input  wire [15:0] analog1r,
	input  wire  [1:0] turbo,            // X / Y repeat fire: 0 off, 1 fast, 2 medium, 3 slow

	// Video (clk_sys)
	output wire  [7:0] R,
	output wire  [7:0] G,
	output wire  [7:0] B,
	output wire        HSync,
	output wire        VSync,
	output wire        HBlank,
	output wire        VBlank,
	output wire        ce_pix,
	output wire        tia_mode_o,      // 2600 image loaded (160 wide)
	output wire        is_pal_o,
	output wire        video_pal_o,     // this frame's geometry is PAL (picks the scaler slot)

	// Audio (clk_sys), unsigned around a midpoint, as MiSTer
	output wire [15:0] AUDIO_L,
	output wire [15:0] AUDIO_R,

	input  wire        clk_74a,

	// SaveKey EEPROM (24LC256) RAM, second port for its save slot (clk_74a)
	input  wire  [1:0] savekey_setting, // 1 on; anything else off (the 7800 core's 0, Auto, was off for every 2600 image)
	input  wire  [1:0] atarivox_setting, // AtariVox voice: 0 off, 1 quiet, 2 normal, 3 loud
	input  wire [12:0] sk_bridge_addr,  // 32 bit word address
	input  wire        sk_bridge_wr,
	input  wire        sk_bridge_rd,    // APF read strobe for this region
	input  wire [31:0] sk_bridge_din,   // big endian: [31:24] is the lowest byte
	output wire [31:0] sk_bridge_dout,  // word latched at the last read strobe

	// Save states (docs/SAVESTATE.md; a26_ss_ctl.sv): the blob at 0x50000000 and
	// the template's save-state and menu signals (clk_74a)
	input  wire [31:0] ss_bridge_addr,
	input  wire        ss_bridge_rd,
	input  wire        ss_bridge_wr,
	input  wire [31:0] ss_bridge_wr_data,
	output wire [31:0] ss_bridge_rd_data,
	input  wire        savestate_start,
	output wire        savestate_start_ack,
	output wire        savestate_start_busy,
	output wire        savestate_start_ok,
	output wire        savestate_start_err,
	input  wire        savestate_load,
	output wire        savestate_load_ack,
	output wire        savestate_load_busy,
	output wire        savestate_load_ok,
	output wire        savestate_load_err,
	input  wire        osnotify_inmenu,
	input  wire        pause_in_menu,   // the Pause in Menu setting (clk_74a)

	// FA2 cartridge flash (256 bytes), second port for its save slot (clk_74a)
	input  wire  [5:0] fa2_bridge_addr, // 32 bit word address
	input  wire        fa2_bridge_wr,
	input  wire        fa2_bridge_rd,   // APF read strobe for this region
	input  wire [31:0] fa2_bridge_din,  // big endian: [31:24] is the lowest byte
	output wire [31:0] fa2_bridge_dout, // word latched at the last read strobe

	// SDRAM
	output wire [12:0] SDRAM_A,
	output wire  [1:0] SDRAM_BA,
	inout  wire [15:0] SDRAM_DQ,
	output wire        SDRAM_DQML,
	output wire        SDRAM_DQMH,
	output wire        SDRAM_nWE,
	output wire        SDRAM_nRAS,
	output wire        SDRAM_nCAS,
	output wire        SDRAM_CLK,
	output wire        SDRAM_CKE,

`ifdef POCKET_BUPCHIP
	// PSRAM cram0 (AS1C8M16PL-70): the BupChip's music assets on die 0,
	// through agg23's psram.sv
	output wire [21:16] cram0_a,
	inout  wire [15:0] cram0_dq,
	input  wire        cram0_wait,
	output wire        cram0_clk,
	output wire        cram0_adv_n,
	output wire        cram0_cre,
	output wire        cram0_ce0_n,
	output wire        cram0_ce1_n,
	output wire        cram0_oe_n,
	output wire        cram0_we_n,
	output wire        cram0_ub_n,
	output wire        cram0_lb_n,

`endif
	// SRAM (AS6C2016-55, 128K x 16): cartridge RAM, Flicker Blend frame,
	// SaveKey and BIOS in POCKET_SRAM builds, idle otherwise
	output wire [16:0] SRAM_A,
	inout  wire [15:0] SRAM_DQ,
	output wire        SRAM_OE_N,
	output wire        SRAM_WE_N,
	output wire        SRAM_UB_N,
	output wire        SRAM_LB_N
);

//////////////////////////////  RESET  ////////////////////////////////////

// Save states (SAVESTATE.md 2): ss_frz holds the machine (every flip-flop of
// the scan chain) and ss_en shifts the chain; ss_ctl drives both. ss_hold is
// either: what the machine drives into logic outside the chain is gated
// with it (the hold rule), so neither a freeze nor the shift's arbitrary
// patterns reach that logic.
wire ss_frz, ss_en;
wire ss_hold = ss_frz | ss_en;
// the chain: ss_si -> main -> pads -> vaxes -> lightgun -> savekey ->
// atarivox -> ms_div/ms_tick (ss_c_end) -> ss_ctl
wire        ss_si, ss_c_main, ss_c_pd, ss_c_va, ss_c_lg, ss_c_sk, ss_c_vx, ss_c_end;
// the RAM state port (RIOT 0, FA2 1, AtariVox 2) and the SRAM cartridge port
wire        ss_ram, ss_rwe;
wire  [1:0] ss_rsel;
wire  [9:0] ss_ra;              // the AtariVox's state port takes all ten bits, the RIOT's and FA2's eight
wire  [7:0] ss_rq_main;
wire [31:0] ss_rd, ss_rq_vox;
wire        ss_t_own, ss_t_rd, ss_t_wr;
wire [16:0] ss_t_addr;
wire  [7:0] ss_t_wdata;
wire        main_cpu_ce, vox_quiet, vox_on_f;
// A reset that comes while the machine is held (the menu's pause: the
// Pocket's Reset, a cartridge load) would find every flip-flop holding and
// be lost; ss_rst_pend keeps it for the chained modules until 16 clk_sys
// after the machine runs again (ss_ctl drops a menu's freeze on a reset).
/* verilator lint_off PROCASSINIT */
reg         ss_rst_pend = 1'b0;
reg   [4:0] ss_rst_cnt = 5'd0;
/* verilator lint_on PROCASSINIT */
wire        reset_m;

reg old_cart_download = 1'b0;
wire mapper_init_busy;
reg reset;
reg [1:0] pll_busy_s = 2'b00;

`ifdef POCKET_DARIA
// DARIA (docs/daria_step7/plan.md P6, P20; the wires are under DARIA below).
// daria_hold: the front end's init_busy, which covers its RAM image (F6),
// holds the console only for an ARM image, so every other load releases on
// the same edge as in a build without DARIA. daria_rt_hold: a PLL retune
// (pll_busy) keeps an ARM image's console in reset for 16 clk_sys past
// pll_busy_s[1]'s fall. daria_fe's cart_reset is masked (daria_rt_mask,
// below) while pll_busy_s[1] is high and for the first 4 clk_sys after it
// falls, so its one rise comes with clk_sys running and no retune under
// way, and F6 starts 8 clocks after it; init_busy holds the console from
// the clock after the rise, inside the 16. The 4 clocks cover a retune that
// follows another at once (pll_region starts again on the next clk_74a when
// the region changed meanwhile): pll_busy_s can see that one clk_74a low as
// one clk_sys low, which unmasked would be a rise, and F6 would then run
// into the second retune. F6 never runs while the PLL is retuned, and no
// other front-end write reaches its RAMs then (daria_we_ok, below). Nor
// does a retune start while F6 runs, or F6 while one is pending: pll_region
// starts a retune only when no load sequence is in progress, so one asked
// for during a sequence waits for its end (core_top.v's is_downloading),
// and daria_rt_pend (below, with region_pll) marks it pending until it
// ends. While it is pending, cart_reset is masked too, and a console reset
// of an ARM image lasts until the retune, so F6 runs once, after it.
wire       daria_hold, daria_arm, daria_rt_pend;
/* verilator lint_off PROCASSINIT */
reg        daria_rt_hold = 1'b0;
reg  [3:0] daria_rt_cnt = 4'd0;
/* verilator lint_on PROCASSINIT */
always @(posedge clk_sys) begin
	daria_rt_hold <= pll_busy_s[1] | (daria_rt_cnt != 4'd0);
	if (pll_busy_s[1])
		daria_rt_cnt <= 4'd15;
	else if (daria_rt_cnt != 4'd0)
		daria_rt_cnt <= daria_rt_cnt - 4'd1;
end
`endif

always @(posedge clk_sys) begin
	if (reset && ss_hold) begin
		ss_rst_pend <= 1'b1;
		ss_rst_cnt  <= 5'd16;
	end else if (!ss_hold && ss_rst_cnt != 5'd0)
		ss_rst_cnt  <= ss_rst_cnt - 5'd1;
	else if (!ss_hold)
		ss_rst_pend <= 1'b0;
end
assign reset_m = reset | ss_rst_pend;

always @(posedge clk_sys) begin
	old_cart_download <= cart_download;
	pll_busy_s <= {pll_busy_s[0], pll_busy};
`ifdef POCKET_DARIA
	reset <= reset_in | cart_download | arfw_download | old_cart_download |
		mapper_init_busy | ~pll_locked | pll_busy_s[1] | daria_hold | (daria_rt_hold & daria_arm) |
		(daria_rt_pend & reset & daria_arm);
`else
	reset <= reset_in | cart_download | arfw_download | old_cart_download |
		mapper_init_busy | ~pll_locked | pll_busy_s[1];
`endif
end

////////////////////////////  CART HEADER  ////////////////////////////////

reg  [39:0] cart_header;
reg   [7:0] cart_region;
reg         cart_is_7800;
reg         tia_mode;
reg         a78_refused;
reg         cart_loaded;
wire [31:0] cart_size;

initial begin
	cart_header = "ATARI";
	cart_region = 0;
	tia_mode = 0;
	a78_refused = 0;
	cart_loaded = 0;
end

// The 7800 core's 7800 BIOS, HSC and BupChip firmware slots are gone: no
// BIOS boots, there is no High Score Cart, and the BupChip's Souper profile
// never runs (souper_profile, below).
wire        use_bios = 1'b0;
// tb_load still prints these two; plan step 6 ports the benches
/* verilator lint_off UNUSEDSIGNAL */
wire        bios_loaded = 1'b0;
wire        hscfw_loaded = 1'b0;
/* verilator lint_on UNUSEDSIGNAL */

// An A78 is refused (plan D8). An image whose bytes 1-5 read "ATARI" is an
// A78, as in the 7800 core, which takes it from the MiSTer wrapper's test
// for headerless 7800 files; anything else is a 2600 image. A refused image
// runs as a 2600 cartridge in the bad game screen's scheme (force_bs, below):
// cart2600.sv's "unsupported" screen, the scheme ELF and BUS images get. No
// save is written for it (fa2_on, use_sk), and nothing in its header
// reaches the console or the region: tia_mode is set at the end of every
// load, the header fields are cleared then, and the region logic treats it
// as a 2600 image (region_pll_hold), so header byte 57 never retunes the PLL.
// cart_is_7800 decides a78_refused and nothing else. Byte 57 is still taken
// during a download, as in the 7800 core, and cleared at its end. MARIA is
// gone (plan step 4), so while a download runs, with the console held in
// reset, cart_region reaches only region_select (its Auto term while tia_en
// is low); the frame fingerprints of 2600 images stay those of 2.2.4's 2600
// mode. The rest of the header (the version, cart type, controller bytes
// 55-56, save byte 58, XM and mapper bytes) is not read: the ports' types
// come from the Port Input menu alone (VIRTUAL CONTROLLERS, below).
always @(posedge clk_sys) begin
	cart_is_7800 <= (cart_header == "ATARI");

	if (cart_download) begin
		tia_mode <= 1'b0;
		a78_refused <= 1'b0;
		cart_loaded <= 1'b1;
		case (ioctl_addr)
			'd01: cart_header[39:32] <= ioctl_dout;
			'd02: cart_header[31:24] <= ioctl_dout;
			'd03: cart_header[23:16] <= ioctl_dout;
			'd04: cart_header[15:8] <= ioctl_dout;
			'd05: cart_header[7:0] <= ioctl_dout;
			'd57: cart_region <= ioctl_dout; // 0=ntsc, 1=pal
			default: ;
		endcase
	end else if (old_cart_download) begin
		// End of the image: every image runs as a 2600 cartridge, a refused
		// A78 too, and none of the header fields apply.
		tia_mode <= 1'b1;
		a78_refused <= cart_is_7800;
		cart_region <= 0;
	end
end

// A 2600 image's size: a78_cart_extent with no A78 is a byte counter.
a78_cart_extent cart_extent
(
	.clk           (clk_sys),
	.cart_download (cart_download),
	.ioctl_wr      (ioctl_wr),
	.ioctl_addr    (ioctl_addr),
	.ioctl_dout    (ioctl_dout),
	.cart_is_7800  (1'b0),
	.tia_mode      (1'b0),
	.cart_size     (cart_size)
);

wire  [5:0] force_bs;
wire        sc;
wire  [2:0] mapper_revision;
wire        cdf_ldx, cdf_ldy, cdf_fetch_offset_enable;
wire  [7:0] cdf_fetch_offset;
wire [31:0] cdfj_entry, cdfj_stack;
wire [15:0] arm_audio_size_addr;

detect2600 detect2600
(
	.clk        (clk_sys),
	.load_start (~old_cart_download && cart_download),
	.load_addr  (ioctl_addr),
	.load_valid (ioctl_wr & cart_download),
	.load_end   (old_cart_download && ~cart_download),
	.cart_size  (cart_size),
	.data       (ioctl_dout),
	.force_bs   (force_bs),
	.sc         (sc),
	.mapper_revision(mapper_revision),
	.cdf_ldx,
	.cdf_ldy,
	.cdf_fetch_offset_enable,
	.cdf_fetch_offset,
	.cdfj_entry,
	.cdfj_stack,
	.arm_audio_size_addr
);

// The bankswitching the core runs (main's force_bs): the bad game screen's
// scheme (ELF, bss_type 32) for a refused A78, else the Mapper menu's
// override (1-31, bss_type's index; core_top.v), else detect2600's.
localparam [5:0] BS_BAD_GAME = 6'd32;
wire  [5:0] run_bs = a78_refused ? BS_BAD_GAME : (|bs_override ? {1'b0, bs_override} : force_bs);

`ifdef POCKET_DARIA
////////////////////////////  DARIA  //////////////////////////////////////
// The 2600 ARM cartridges (DPC+, CDF, CDFJ, CDFJ+) on the DARIA front end
// (core/bupchip/daria_fe.sv, u_fe below) and the BupChip's CPU in its 2600
// profile (bupchip, below). docs/DARIA_CORE.md; docs/daria_step7/plan.md 2.
//
// daria_fbs is the bankswitching the core runs (run_bs, above). The front
// end's scheme is it only while tia_mode, a register, says an image is
// loaded; a refused A78's scheme is the bad game screen's, so it never
// starts the front end, the override set or not (P5). The profile is the same
// condition registered; daria_ram32 is top.sv's mapper_ram_size == 32768.
// bupchip's level inputs come from clk_sys registers, so that its first
// clk_arm flops sample one register each (P21): daria_ram32_r, and
// daria_mres_r for the mapper reset (top.sv's effective_reset, an OR of
// two registers).
wire  [5:0] daria_fbs    = run_bs;
wire  [5:0] daria_scheme = tia_mode ? daria_fbs : 6'd0;
wire        daria_ram32  = daria_fbs == 6'd23 && mapper_revision == 3'd3;
assign      daria_arm    = daria_scheme == 6'd21 || daria_scheme == 6'd23;
wire        daria_reset;                     // main's effective_reset
/* verilator lint_off PROCASSINIT */
reg         daria_profile = 1'b0;
reg         daria_ram32_r = 1'b0;
reg         daria_mres_r  = 1'b1;
/* verilator lint_on PROCASSINIT */
always @(posedge clk_sys) begin
	daria_profile <= tia_mode && (daria_fbs == 6'd21 || daria_fbs == 6'd23);
	daria_ram32_r <= daria_ram32;
	if (!ss_hold) daria_mres_r <= daria_reset;   // ss hold
end

// The front end's side of the system module and of the BupChip
wire [12:0] daria_a_in;
wire        daria_pclk0, daria_pclk1, daria_access;
assign      daria_pclk1 = main_cpu_ce;
wire  [7:0] daria_fe_do;
wire        daria_fe_oe, daria_call_busy, daria_dma_busy, daria_init_busy;
wire        daria_call_tog, daria_ret_tog, daria_ready, daria_cart_win;
wire        daria_smp_req, daria_smp_ack;
wire [18:0] daria_smp_addr;
wire  [7:0] daria_smp_data;
wire [12:0] daria_fea_addr, daria_feb_addr, daria_crb_addr;
wire [31:0] daria_fea_q, daria_feb_q, daria_crb_q, daria_crb_wd, daria_stb_q, daria_stb_wd;
wire        daria_crb_we, daria_stb_we;
wire  [3:0] daria_crb_be, daria_stb_be;
wire  [7:0] daria_stb_addr;
`ifdef BUP_DEBUG
wire        daria_dbg_locked, daria_dbg_unlock;   // u_fe's P22 exports, for the overlay
`endif
assign      daria_hold = daria_init_busy & daria_arm;

// P20 for the front end's other writes: none reaches cart RAM or state RAM
// (bupchip's port B write enables) while pll_busy_s[1] is high, unless F6
// runs. A DPC+ copy or fill that the 6507 started just before pll_busy
// rose runs on with the console in reset, a few hundred clk_sys for a
// long copy against the about 50 between pll_busy and the PLL's stop, so
// it would write while the clocks stop. The retune's F6 rewrites all of
// the cart RAM and clears the front end's state RAM words ($00-$1F), as at
// power-up, so a dropped write is never missed (the 6507, held in reset,
// posts no call). F6 itself (init_busy) is not gated: it never meets a
// retune, as none is pending or under way when F6 starts and none can be
// asked for while it runs (daria_rt_pend, region_pll), and a retune starts
// F6 only after it ends (daria_rt_mask).
wire        daria_we_ok = ~pll_busy_s[1] | daria_init_busy;
`endif

////////////////////////////  MEMORY  /////////////////////////////////////

wire [24:0] cart_addr;
wire        cart_read;
wire  [7:0] cart_data_sd;
wire  [7:0] cart_data_rom;
wire        cart_busy;
wire  [7:0] cart_din;
// top.sv's AB (the 7800 core's BIOS address too) and R/W: the DARIA front
// end's and the benches' (a build without DARIA reads neither)
/* verilator lint_off UNUSEDSIGNAL */
wire [15:0] bios_addr;
wire        RW;
/* verilator lint_on UNUSEDSIGNAL */
/* verilator lint_off UNUSEDSIGNAL */
wire  [7:0] din;                    // the CPU's write byte: DARIA's d_in (the 7800 core's HSC RAM took it too)
/* verilator lint_on UNUSEDSIGNAL */

// Every image, a refused A78 too, goes into the SDRAM as it is.
wire [24:0] cart_write_addr = ioctl_addr;

// The "no cartridge" image MiSTer boots into when nothing is loaded. The
// Pocket's cartridge slot is required, so the core never runs without a
// cartridge and the image is never seen: POCKET_SRAM builds leave it out
// (16 block RAMs). sim/tb_system runs its test programs from this image, so
// the simulation keeps it (KEEP_NOCART_ROM).
`ifdef POCKET_SRAM
`ifndef KEEP_NOCART_ROM
`define NO_NOCART_ROM
`endif
`endif
`ifdef NO_NOCART_ROM
assign cart_data_rom = 8'hFF;
`else
spram #(
	.addr_width(14),
	.mem_name("Cart"),
	.mem_init_file("mem0.mif"),
	.sim_init_file("rtl/mem0.hex")
) cart_rom
(
	.address (cart_addr[13:0]),
	.clock   (clk_sys),
	.data    (8'd0),
	.wren    (1'b0),
	.cs      (1'b1),
	.q       (cart_data_rom)
);
`endif

sdram sdram
(
	.SDRAM_DQ   (SDRAM_DQ),
	.SDRAM_A    (SDRAM_A),
	.SDRAM_DQML (SDRAM_DQML),
	.SDRAM_DQMH (SDRAM_DQMH),
	.SDRAM_BA   (SDRAM_BA),
	.SDRAM_nCS  (),
	.SDRAM_nWE  (SDRAM_nWE),
	.SDRAM_nRAS (SDRAM_nRAS),
	.SDRAM_nCAS (SDRAM_nCAS),
	.SDRAM_CLK  (SDRAM_CLK),
	.SDRAM_CKE  (SDRAM_CKE),

	.clk        (clk_sdram),
	.init       (~pll_locked),

	.ch0_addr   (cart_download ? cart_write_addr : cart_addr),
	.ch0_wr     (cart_download ? (ioctl_wr & cart_download) : 1'b0),
	.ch0_din    (cart_download ? ioctl_dout : cart_din),
	.ch0_rd     (cart_read & ~cart_download & ~reset & ~ss_en),   // ss hold: re-read after the shift
	.ch0_dout   (cart_data_sd),
	.ch0_busy   (cart_busy)
);

// SaveKey: a 24LC256 I2C EEPROM on controller port 2, SDA on PA2 and SCL on
// PA3, as on MiSTer (EEPROM_24LC0X from the MiSTer core). Its 32 KiB live in
// the SRAM (POCKET_SRAM) or in block RAM, whose other port is the shared
// savekey.sav slot, through save_ram_dp and its APF read latch.
//
// The menu's SaveKey item is Off or On, Off by default (plan D6, the owner's
// answer): there is no header to ask for it, and On takes port 2's PA2
// (LEFT, paddle 3's button) and PA3 from every game. The 7800 core's Auto
// (0) followed an A78 header only, so for a 2600 image it was Off, as 0 is
// here. A refused A78 never has it.
wire use_sk = (savekey_setting == 2'd1) && ~a78_refused;

/* verilator lint_off UNUSEDSIGNAL */
wire  [7:0] PAout;                  // [3:2] SaveKey, [0] AtariVox; the rest unused
/* verilator lint_on UNUSEDSIGNAL */
wire        sk_sda;
wire  [7:0] sk_ram_q, sk_ram_d;
wire [14:0] sk_ram_addr;
wire        sk_ram_wr, sk_ram_rd, sk_ram_done;

EEPROM_24LC0X #(
	.ADDR_WIDTH (15),
	.PAGE_WIDTH (6)
) savekey (
	.ss_en          (ss_en),
	.ss_frz         (ss_frz),
	.ss_si          (ss_c_lg),
	.ss_so          (ss_c_sk),
	.clk            (clk_sys),
	.ce             (1'b1),
	.reset          (reset_m | ~use_sk),
	.SCL            (PAout[3]),
	.SDA_in         (PAout[2]),
	.SDA_out        (sk_sda),
	.E_id           (3'd0),
	.WC_n           (1'b0),
	.data_from_ram  (sk_ram_q),
	.data_to_ram    (sk_ram_d),
	.ram_addr       (sk_ram_addr),
	.ram_read       (sk_ram_rd),
	.ram_write      (sk_ram_wr),
	.ram_done       (sk_ram_done)
);

`ifdef POCKET_SRAM
// The SaveKey image lives in the SRAM. The EEPROM model holds ram_read or
// ram_write until ram_done; one toggle asks sram_ctrl, its toggle answers.
reg  sk_req = 1'b0, sk_pend = 1'b0;
wire sk_ack;
assign sk_ram_done = sk_pend && (sk_ack == sk_req);
always @(posedge clk_sys) begin
	if (sk_ram_done)
		sk_pend <= 1'b0;
	else if ((sk_ram_rd | sk_ram_wr) && !sk_pend && !ss_hold) begin   // ss hold
		sk_pend <= 1'b1;
		sk_req <= ~sk_req;
	end
end
`else
assign sk_ram_done = 1'b1;
save_ram_dp #(.WORD_ADDR_BITS(13), .BLANK(8'hFF)) sk_ram
(
	.clk_a  (clk_sys),
	.addr_a (sk_ram_addr),
	.din_a  (sk_ram_d),
	.we_a   (sk_ram_wr),
	.dout_a (sk_ram_q),

	.clk_b  (clk_74a),
	.addr_b (sk_bridge_addr),
	.din_b  (sk_bridge_din),
	.we_b   (sk_bridge_wr),
	.rd_b   (sk_bridge_rd),
	.dout_b (sk_bridge_dout)
);
`endif

// FA2 flash: the 256 bytes an FA2 cartridge (Star Castle Arcade) keeps in its
// flash. mapper_fa2.sv copies its work RAM to and from them through the
// fa2_nvram_* port, a byte per request/ready handshake. Upstream's
// fa2_nvram_bridge.sv answers the handshake, as on MiSTer, from a save_ram_dp
// whose other port is the fa2.sav save slot: one shared file for every FA2
// game. A new file is blank as $FF, as an erased flash (the
// unconnected port this replaces read $FF too). The Pocket writes the file in
// before the core runs, so the bridge never waits for a load, and it writes
// every save slot back itself, so the mapper's dirty pulse has no use here.
// The port is on only for a 2600 image (fa2_on: an image is loaded, tia_mode,
// and it is no A78). detect2600.sv classifies every image, A78s too, and
// takes some A78 payloads for FA2 (24 or 28 KiB, or 32 KiB with a zero
// tail). A refused A78 runs the bad game screen's scheme, not mapper_fa2.sv,
// so it asks for no save anyway; fa2_on keeps the slot out of reach all the
// same, and during a download and before the first (tia_mode low), when
// the 7800 core ran in 7800 mode. With fa2_on low the bridge sees no request
// and the mapper gets the answers of the unconnected port this replaces
// (ready 1, $FF), so it finishes any copy without touching the slot.
wire       fa2_on = tia_mode & ~a78_refused;
wire       fa2_req, fa2_we, fa2_rdy, fa2_ram_we;
wire [7:0] fa2_addr, fa2_wdata, fa2_rdata, fa2_ram_addr, fa2_ram_d, fa2_ram_q;
/* verilator lint_off UNUSEDSIGNAL */
wire       fa2_ram_cs;                  // the bridge's select; save_ram_dp has none
/* verilator lint_on UNUSEDSIGNAL */

fa2_nvram_bridge fa2_bridge
(
	.clk                (clk_sys),
	.reset              (reset),
	.new_image          (1'b0),
	.backing_busy       (1'b0),
	.file_load_complete (1'b1),
	.request            (fa2_req & fa2_on & ~ss_hold),   // ss hold
	.write              (fa2_we),
	.addr               (fa2_addr),
	.wdata              (fa2_wdata),
	.ready              (fa2_rdy),
	.rdata              (fa2_rdata),
	.backing_rdata      (fa2_ram_q),
	.backing_cs         (fa2_ram_cs),
	.backing_write      (fa2_ram_we),
	.backing_addr       (fa2_ram_addr),
	.backing_wdata      (fa2_ram_d)
);

save_ram_dp #(.WORD_ADDR_BITS(6), .BLANK(8'hFF)) fa2_ram
(
	.clk_a  (clk_sys),
	.addr_a (fa2_ram_addr),
	.din_a  (fa2_ram_d),
	.we_a   (fa2_ram_we),
	.dout_a (fa2_ram_q),

	.clk_b  (clk_74a),
	.addr_b (fa2_bridge_addr),
	.din_b  (fa2_bridge_din),
	.we_b   (fa2_bridge_wr),
	.rd_b   (fa2_bridge_rd),
	.dout_b (fa2_bridge_dout)
);

//////////////////////////////  INPUT  ////////////////////////////////////

// The RGB picture and its timing as top.sv sends them. The module's video
// outputs are these, or the composite decoder's picture (end of the module);
// everything inside that needs the timing (turbo, the light gun, the DARIA
// status) keeps to these.
wire [7:0] rgb_r, rgb_g, rgb_b;
wire       rgb_hs, rgb_vs, rgb_hb, rgb_vb, rgb_ce;
// top.sv's composite signal (composite_out, on the TIA's codes), for the
// Composite setting
wire signed [23:0] comp;
wire        comp_tog, comp_hs, comp_vs, comp_hb, comp_vb;
wire  [9:0] comp_burst_start, comp_burst_len;

// Turbo: X repeats fire 1 (as A does) and Y fire 2 (as B does), the
// button next to each on the Pocket's diamond; A and B stay plain. Switching
// every 2, 3 or 4 frames: 15, 10 or 7.5 presses a second at 60 Hz. Counted
// in frames so each press and release lasts whole frames, which games that
// read the buttons once a frame need.
reg  [1:0] turbo_cnt = 2'd0;
reg        turbo_on = 1'b1;
reg        turbo_vs = 1'b0;
always @(posedge clk_sys) if (!ss_hold) begin   // ss hold: input conditioning, not saved
	turbo_vs <= rgb_vs;
	if (rgb_vs && !turbo_vs) begin
		if (turbo_cnt >= turbo) begin
			turbo_cnt <= 2'd0;
			turbo_on  <= ~turbo_on;
		end else
			turbo_cnt <= turbo_cnt + 1'd1;
	end
end
wire turbo_gate = (turbo == 2'd0) | turbo_on;

// joy bits: 4 fire 1 (A or X), 5 fire 2 (B or Y), 9 A, 10 B, 11 X, 12 Y
function [15:0] with_turbo(input [15:0] j, input gate);
	begin
		with_turbo    = j;
		with_turbo[4] = j[9]  | (j[11] & gate);
		with_turbo[5] = j[10] | (j[12] & gate);
	end
endfunction

wire [15:0] joy0t = with_turbo(joy0, turbo_gate);
wire [15:0] joy1t = with_turbo(joy1, turbo_gate);
wire [15:0] joya = swap_joysticks ? joy1t : joy0t;
wire [15:0] joyb = swap_joysticks ? joy0t : joy1t;

wire  [7:0] PAin, PBin, PBout;
wire        PAread;
wire  [3:0] iout;
wire  [3:0] i_read;
wire        tia_en;
wire        tia_hsync, tia_f1, tia_pal;
reg   [3:0] idump;
reg   [1:0] ilatch;
reg   [7:0] pa_in_r;

// The TV Type switch (Colour/B&W, PB3). The menu's Colour/B&W item sets it,
// and L (the 7800 core's Pause button) toggles it, as on MiSTer, until the
// menu item changes or the next cartridge load, which both set it to the
// item's value again (plan O6). With the item at Colour and L untouched it
// is the 7800 core's switch, which only L moved.
reg bw_mode = 1'b0;
reg old_bw = 1'b0;
/* verilator lint_off PROCASSINIT */
reg bw_set_d = 1'b0;
/* verilator lint_on PROCASSINIT */
wire is_bw = (joya[6] | joyb[6]) & tia_en;
always @(posedge clk_sys) begin
	old_bw <= is_bw;
	bw_set_d <= bw_setting;
	if (cart_download || bw_setting != bw_set_d)
		bw_mode <= bw_setting;
	else if (~old_bw & is_bw & ~ss_hold)   // ss hold
		bw_mode <= ~bw_mode;
end

// Two-button sensing on the 7800: PB2/PB4 low selects two-button mode.
wire joya_b2 = ~PBout[2] && ~tia_en;
wire joyb_b2 = ~PBout[4] && ~tia_en;

//////////////////////////  VIRTUAL CONTROLLERS  ///////////////////////////
//
// Port types use MiSTer's numbers: 0 none, 1 joystick, 2 light gun,
// 3 paddles, 6 driving, 9 Booster Grip, 10 dual stick (MiSTer's Robotron).
// A 2600 image names no controller, so the Port Input menu alone sets each
// port: its 0 (the menu's "Joystick") and 1 are the joystick, and paddle and
// driving games need their menu value. (The 7800 core's Auto, 0, took an A78
// header's controller byte; for a 2600 image it was the joystick too.)
function [7:0] menu_port_type(input [2:0] m);
	case (m)
		3'd1: menu_port_type = 8'd1;
		3'd2: menu_port_type = 8'd3;
		3'd3: menu_port_type = 8'd6;
		3'd4: menu_port_type = 8'd2;
		3'd5: menu_port_type = 8'd10;
		3'd6: menu_port_type = 8'd9;
		default: menu_port_type = 8'd1;
	endcase
endfunction

wire [7:0] porta_type = menu_port_type(port1_input);
wire [7:0] portb_type = menu_port_type(port2_input);

// The D-pad and docked analog sticks become positions (virtual_axis5.sv).
// A or B is the paddle button, fire or trigger; X held moves slowly and
// finely, Y held moves fast. Controllers 1 and 2 are the two paddles on port
// 1 (2600 paddles come in pairs), 3 and 4 the two on port 2.
wire [15:0] ana_a = swap_joysticks ? analog1 : analog0;
wire [15:0] ana_b = swap_joysticks ? analog0 : analog1;

// (save states: ms_div and ms_tick are the chain's last 15 bits, after the
// AtariVox: ss_c_vx to ss_c_end)
reg [13:0] ms_div = 14'd0;
reg        ms_tick = 1'b0;
always @(posedge clk_sys)
	if (ss_en)
		{ms_div, ms_tick} <= {ss_c_vx, ms_div};
	else if (!ss_frz) begin
		ms_tick <= 1'b0;
		if (ms_div == 14'd14317) begin
			ms_div  <= 14'd0;
			ms_tick <= 1'b1;
		end else
			ms_div <= ms_div + 1'd1;
	end
assign ss_c_end = ms_tick;

wire [15:0] vjoy [4];
assign vjoy[0] = joya;
assign vjoy[1] = joyb;
assign vjoy[2] = joy2;
assign vjoy[3] = joy3;
wire [15:0] vana [4];
assign vana[0] = ana_a;
assign vana[1] = ana_b;
assign vana[2] = analog2;
assign vana[3] = analog3;

wire  [7:0] vx_pos [4];
wire [15:0] vx_phase [2];   // driving: ports 1 and 2 only
wire  [3:0] vbutton;
genvar vi;
generate
	for (vi = 0; vi < 4; vi = vi + 1) begin : vaxis
		// joy bits: 0 R, 1 L, 2 D, 3 U, 9 A, 10 B, 11 X, 12 Y
		assign vbutton[vi] = vjoy[vi][9] | vjoy[vi][10];
	end
endgenerate

// Dual stick (Robotron: 2084 and other twin-stick games), as MiSTer's
// Robotron mode: one controller drives both ports. Port 1 moves, from the
// D-pad or left stick; port 2 fires in a direction, from the face buttons in
// their diamond (X up, B down, Y left, A right) or the right stick.
wire [15:0] anr_a = swap_joysticks ? analog1r : analog0r;
wire  [3:0] stick_l, stick_r;
stick_dirs dual_left  (.clk(clk_sys), .reset(cart_download), .stick(ana_a), .dirs(stick_l));
stick_dirs dual_right (.clk(clk_sys), .reset(cart_download), .stick(anr_a), .dirs(stick_r));
wire       dual_stick = (porta_type == 8'd10) || (portb_type == 8'd10);
wire [3:0] dual_move_raw = joya[3:0] | stick_l;                                // U D L R = 3..0
wire [3:0] dual_fire_raw = {joya[11], joya[10], joya[12], joya[9]} | stick_r;

// A joystick can't push up and down (or left and right) at once, but four
// face buttons can, and so can a stick plus the D-pad. Robotron doesn't
// expect it: opposite directions together stopped its fire stick and
// corrupted the screen. Of an opposite pair held together, the one pressed
// last wins, as on arcade stick encoders.
reg  [3:0] dual_move_d = 4'd0, dual_fire_d = 4'd0;
reg  [1:0] move_last = 2'b00, fire_last = 2'b00;   // [0] R/L: 1 = R newer; [1] D/U: 1 = D newer
always @(posedge clk_sys) begin
	dual_move_d <= dual_move_raw;
	dual_fire_d <= dual_fire_raw;
	if (dual_move_raw[0] & ~dual_move_d[0]) move_last[0] <= 1'b1;
	if (dual_move_raw[1] & ~dual_move_d[1]) move_last[0] <= 1'b0;
	if (dual_move_raw[2] & ~dual_move_d[2]) move_last[1] <= 1'b1;
	if (dual_move_raw[3] & ~dual_move_d[3]) move_last[1] <= 1'b0;
	if (dual_fire_raw[0] & ~dual_fire_d[0]) fire_last[0] <= 1'b1;
	if (dual_fire_raw[1] & ~dual_fire_d[1]) fire_last[0] <= 1'b0;
	if (dual_fire_raw[2] & ~dual_fire_d[2]) fire_last[1] <= 1'b1;
	if (dual_fire_raw[3] & ~dual_fire_d[3]) fire_last[1] <= 1'b0;
end

function [3:0] last_wins(input [3:0] d, input [1:0] last);
	begin
		last_wins = d;
		if (d[0] & d[1]) begin last_wins[0] = last[0]; last_wins[1] = ~last[0]; end
		if (d[2] & d[3]) begin last_wins[2] = last[1]; last_wins[3] = ~last[1]; end
	end
endfunction

wire [3:0] dual_move = last_wins(dual_move_raw, move_last);
wire [3:0] dual_fire = last_wins(dual_fire_raw, fire_last);

// Light-gun crosshair Y, on whichever port has the gun.
// One gun. It goes on port 1 when port 1 is a light gun, whatever port 2
// is: Sentinel's header asks for a gun on both ports, and MiSTer's choice of
// port 2 then left the gun on controller 2 and port 1 a joystick.
wire       gun_port = (portb_type == 8'd2) && (porta_type != 8'd2);  // 0: port 1, 1: port 2
wire       gun_en   = (porta_type == 8'd2) || gun_port;
wire [15:0] gun_joy = gun_port ? joyb : joya;
wire  [7:0] gun_y;

// The four controllers' axes (0-3) and the gun's Y (4), as one time-shared
// engine (virtual_axis5.sv): axis k updates k clk_sys after ms_tick.
wire [39:0] vx_position;
wire [31:0] vx_phase01;
virtual_axis5 vaxes (
	.ss_en    (ss_en),
	.ss_frz   (ss_frz),
	.ss_si    (ss_c_pd),
	.ss_so    (ss_c_va),
	.clk      (clk_sys),
	.reset    (cart_download),
	.tick     (ms_tick),
	.neg      ({gun_joy[3],  vjoy[3][1],  vjoy[2][1],  vjoy[1][1],  vjoy[0][1]}),
	.pos      ({gun_joy[2],  vjoy[3][0],  vjoy[2][0],  vjoy[1][0],  vjoy[0][0]}),
	.slow     ({gun_joy[11], vjoy[3][11], vjoy[2][11], vjoy[1][11], vjoy[0][11]}),
	.fast     ({gun_joy[12], vjoy[3][12], vjoy[2][12], vjoy[1][12], vjoy[0][12]}),
	.analog   ({gun_port ? ana_b[15:8] : ana_a[15:8], vana[3][7:0], vana[2][7:0], vana[1][7:0], vana[0][7:0]}),
	.position (vx_position),
	.phase    (vx_phase01)
);
assign vx_pos[0]   = vx_position[7:0];
assign vx_pos[1]   = vx_position[15:8];
assign vx_pos[2]   = vx_position[23:16];
assign vx_pos[3]   = vx_position[31:24];
assign gun_y       = vx_position[39:32];
assign vx_phase[0] = vx_phase01[15:0];
assign vx_phase[1] = vx_phase01[31:16];
wire [7:0] gun_ax = gun_port ? vx_pos[1] : vx_pos[0];

// lightgun.sv's joystick mode (JOY_X/Y offset by 128) puts the crosshair
// 1.5 x X pixels across and Y - 8 lines down, so scale the 0..255 axes to the
// picture: 160 pixels wide and 240 lines tall (a PAL picture is taller, and
// its bottom lines are out of the gun's reach). The other factors are the
// 7800 core's MARIA picture (372 wide with the border, 224 lines without
// Show Overscan, both 7800 settings tied off on the Pocket), which applied
// while tia_en was low: in the 2600 core, while the console is in reset.
wire [7:0] gun_kx = tia_en ? 8'd107 : 8'd248;
wire [7:0] gun_ky = video_pal_o ? 8'd248 : tia_en ? 8'd240 : 8'd224;
wire [15:0] gun_mx = gun_ax * gun_kx;
wire [15:0] gun_my = gun_y * gun_ky;
wire [7:0] gun_x  = gun_mx[15:8];
wire [7:0] gun_yl = gun_my[15:8] + 8'd8;

// Paddles: four of MiSTer's paddle_timer, clock for clock, with one shared
// calibration engine (paddle_timer4.sv): each charges the pot line to the
// position, with the same polarity as its analog path (right = lower
// resistance).
wire [3:0] paddle_en = {(portb_type == 8'd3) ? 2'b11 : 2'b00, (porta_type == 8'd3) ? 2'b11 : 2'b00};
wire [3:0] pad_wire;
paddle_timer4 pads (
	.ss_en   (ss_en),
	.ss_frz  (ss_frz),
	.ss_si   (ss_c_main),
	.ss_so   (ss_c_pd),
	.clk     (clk_sys),
	.ce      (1'b1),
	.reset   ({4{reset_m}} | ~paddle_en),
	.kohms   ({~vx_pos[3], ~vx_pos[2], ~vx_pos[1], ~vx_pos[0]}),
	.clear   (~iout[1]),
	.read    (i_read),
	.charged (pad_wire)
);

// Driving controller: the gray code Stella uses (3, 1, 0, 2 turning right),
// on the up (bit 0) and down (bit 1) lines.
function [1:0] drive_gray(input [1:0] q);
	case (q)
		2'd0: drive_gray = 2'd3;
		2'd1: drive_gray = 2'd1;
		2'd2: drive_gray = 2'd0;
		2'd3: drive_gray = 2'd2;
	endcase
endfunction
wire [1:0] drive_a = drive_gray(vx_phase[0][15:14]);
wire [1:0] drive_b = drive_gray(vx_phase[1][15:14]);

// Light gun, MiSTer's lightgun.sv driven like its joystick mode.
wire gun_target, gun_sensor, gun_trigger;
lightgun lightgun (
	.ss_en        (ss_en),
	.ss_frz       (ss_frz),
	.ss_si        (ss_c_va),
	.ss_so        (ss_c_lg),
	.CLK          (clk_sys),
	.RESET        (reset_m),
	.MOUSE        (25'd0),
	.MOUSE_XY     (1'b0),
	.LIGHT        (|core_r[7:4] || |core_g[7:4] || |core_b[7:4]),
	.H_WIDTH      (tia_en ? 10'd160 : 10'd372),     // 372: MARIA's width, in reset (gun_kx)
	.JOY_X        ({~gun_x[7], gun_x[6:0]}),
	.JOY_Y        ({~gun_yl[7], gun_yl[6:0]}),
	.JOY_TRIG     (gun_port ? vbutton[1] : vbutton[0]),
	.HDE          (~rgb_hb),
	.VDE          (~VBlank_orig),
	.CE_PIX       (rgb_ce),
	.BTN_MODE     (1'b0),
	.SIZE         (2'd1),
	.SENSOR_DELAY (tia_en ? 8'd20 : 8'd48),
	.LINE_DELAY   (tia_en ? 8'd1 : 8'd20),
	.TARGET       (gun_target),
	.SENSOR       (gun_sensor),
	.TRIGGER      (gun_trigger)
);

// The crosshair, drawn over the picture in red, as on MiSTer. (BUP_DEBUG
// builds draw the BupChip's status over that; see the end of the module.)
wire [7:0] pic_r = (gun_en & gun_target) ? 8'd255 : core_r;
wire [7:0] pic_g = (gun_en & gun_target) ? 8'd0   : core_g;
wire [7:0] pic_b = (gun_en & gun_target) ? 8'd0   : core_b;

always @(*) begin
	// P2 F1, P2 F2, P1 F1, P1 F2
	idump = tia_en ? {(|portb_type ? 1'b0 : ~joyb[5]), 1'd0, (|porta_type ? 1'b0 : ~joya[5]), 1'd0} :
		{joyb[4], joyb[5], joya[4], joya[5]};
	pa_in_r[7:4] = {~joya[0], ~joya[1], ~joya[2], ~joya[3]}; // P1: R L D U
	pa_in_r[3:0] = {~joyb[0], ~joyb[1], ~joyb[2], ~joyb[3]}; // P2: R L D U
	ilatch[0] = tia_en ? ~joya[4] : ~(joya[4] || joya[5]);    // P1 Fire
	ilatch[1] = tia_en ? ~joyb[4] : ~(joyb[4] || joyb[5]);    // P2 Fire

	case (porta_type)
		8'd0: begin pa_in_r[7:4] = 4'b1111; ilatch[0] = 1'b1; idump[1:0] = 2'b00; end
		8'd2: if (~gun_port) begin pa_in_r[7:4] = {3'b111, gun_trigger}; ilatch[0] = ~gun_sensor; idump[1:0] = 2'b00; end
		8'd3: begin pa_in_r[7:4] = {~vbutton[0], ~vbutton[1], 2'b11}; idump[1:0] = pad_wire[1:0]; ilatch[0] = 1'b1; end
		8'd6: begin pa_in_r[7:4] = {2'b11, drive_a}; ilatch[0] = ~vbutton[0]; idump[1:0] = 2'b00; end
		// Booster Grip: its trigger (B) on INPT1 and booster (X) on INPT0
		8'd9: idump[1:0] = {joya[10], joya[11]};
		default: ;
	endcase
	case (portb_type)
		8'd0: begin pa_in_r[3:0] = 4'b1111; ilatch[1] = 1'b1; idump[3:2] = 2'b00; end
		8'd2: if (gun_port) begin pa_in_r[3:0] = {3'b111, gun_trigger}; ilatch[1] = ~gun_sensor; idump[3:2] = 2'b00; end
		8'd3: begin pa_in_r[3:0] = {~vbutton[2], ~vbutton[3], 2'b11}; idump[3:2] = pad_wire[3:2]; ilatch[1] = 1'b1; end
		8'd6: begin pa_in_r[3:0] = {2'b11, drive_b}; ilatch[1] = ~vbutton[1]; idump[3:2] = 2'b00; end
		8'd9: idump[3:2] = {joyb[10], joyb[11]};
		default: ;
	endcase

	if (dual_stick) begin
		pa_in_r = ~{dual_move[0], dual_move[1], dual_move[2], dual_move[3],
		            dual_fire[0], dual_fire[1], dual_fire[2], dual_fire[3]};
		ilatch  = 2'b11;
		idump   = 4'b0000;
	end

	// In two button mode pin 6 is pulled up strongly and will not lower.
	if (joya_b2) ilatch[0] = 1'b1;
	if (joyb_b2) ilatch[1] = 1'b1;
end

// With the SaveKey on, PA2 reads the EEPROM's SDA (the RIOT ANDs it with its
// own output, so a released pin reads the EEPROM).
// With the AtariVox's voice on, PA1 (port 2 DOWN) also reads its "buffer
// half full" line, low while it holds 32 bytes or more.
`ifdef POCKET_ATARIVOX
wire vox_down_n;
wire pa1_in = pa_in_r[1] & vox_down_n;
`else
wire pa1_in = pa_in_r[1];
`endif
assign PAin = use_sk ? {pa_in_r[7:3], sk_sda, pa1_in, pa_in_r[0]} : pa_in_r;


assign PBin[7] = ~diff_right_b;           // Right difficulty: 1 = A
assign PBin[6] = ~diff_left_b;            // Left difficulty
assign PBin[5] = PBout[5];                // Not connected
assign PBin[4] = PBout[4];                // Two button sensing
assign PBin[3] = tia_en ? ~bw_mode : (~joya[6] & ~joyb[6]); // Pause / Colour-B&W
assign PBin[2] = PBout[2];                // Two button sensing
assign PBin[1] = ~joya[7] & ~joyb[7];     // Select
assign PBin[0] = ~joya[8] & ~joyb[8];     // Reset

//////////////////////////////  SYSTEM  ///////////////////////////////////

// A 2600 image's region is measured from its video (the TIA's auto_pal). That
// measurement restarts with the core's reset, and switching the master clock
// to PAL resets the core, so the result is latched here until the next cart
// load. The latch alone does not keep a PAL 2600 game in PAL: while the
// console is in reset (tia_en low, as through every retune) Auto reads
// cart_region[0] instead. The PLL is therefore asked for region_pll (below),
// which holds a 2600 image's region through its console resets.
reg tia_pal_seen = 1'b0;
always @(posedge clk_sys)
	if (cart_download)
		tia_pal_seen <= 1'b0;
	else if (tia_pal && !ss_hold)   // ss hold
		tia_pal_seen <= 1'b1;

wire region_select = (region_setting == 2'd0) ?
	(tia_en ? (tia_pal | tia_pal_seen) : cart_region[0]) : (region_setting == 2'd2);

// The region asked of the PLL (is_pal_o, core_top.v's pll_region, whose
// retune holds the console in reset through pll_busy). It follows
// region_select a clock later, but is held while a 2600 image's region is not
// known: during its download (once the header shows no A78) and the clock
// after it, and while its console is in reset (tia_mode, tia_en low).
// Unheld, region_select falls to cart_region[0] whenever a 2600 image's
// console is in reset: 0 (cleared at the image's end), or the image's byte
// 57 during its download. A PAL game's own retune, whose reset outlasts it,
// would then ask for NTSC, that retune's reset for PAL again, and so on
// without end; and a load's end could start a retune to a stale byte 57's
// region. In the 7800 core an A78 was not held: its region followed its
// header. A Region setting changed while a 2600 image's console is in reset
// reaches the PLL when it is released. A register, so that is_pal_o leaves
// clk_sys without glitches (pll_region samples it on clk_74a).
//
// openFPGA-2600: the region logic never sees an A78 (plan 4.1). rgn_a78 is
// what it reads where the 7800 core read cart_is_7800, and it is 0, so a
// refused A78 is held as a 2600 image is: its byte 57 never reaches the
// PLL, and once released its region is the bad game screen's, measured by
// the TIA. The A78 branches below are left as they are (tb_region, which
// cuts this block out with sim/region_unit.py, drives rgn_a78 as the 7800
// core's cart_is_7800 and still checks them); synthesis drops them.
wire rgn_a78 = 1'b0;
/* verilator lint_off PROCASSINIT */
reg region_pll = 1'b0;
/* verilator lint_on PROCASSINIT */
wire region_pll_hold = ((cart_download | old_cart_download) & ~rgn_a78) | (tia_mode & ~tia_en);
`ifdef POCKET_DARIA
// DARIA (P20; the D review's finding 3). pll_region starts a retune only
// while no load sequence is in progress (its loading input, core_top.v's
// is_downloading, high from a slot's requestwrite to allcomplete, across
// every slot), so a region asked for during a sequence waits for the
// sequence's end, which can come at any time, during an F6 too. daria_rgn
// is the region of the PLL's last completed retune (pll_region's pll_pal,
// on clk_sys: region_pll, taken on the clock after pll_busy_s[1] falls),
// and daria_rt_pend marks a retune asked for and not yet completed. For
// daria_rgn to be exact, region_pll changes only when none is pending or
// under way, except in an A78's header and in the withdrawal (below), where
// pll_region cannot start one; so each retune is to the one region asked
// for since the last, and pll_region never starts a second one as the first
// ends. region_pll is
// - frozen while pll_busy_s[1] is high or a retune is pending, except in an
//   A78's header (below);
// - frozen while an ARM image's console is in reset (daria_reset), so that
//   it never changes on the clock where daria_fe sees a reset rise (tia_en,
//   which region_pll_hold reads, falls a clock after the reset rises) or
//   while F6 runs; a 2600 image's region is held then anyway;
// - withdrawn, set to daria_rgn, while a 2600 image downloads (when
//   region_pll_hold holds it anyway): a retune still pending from earlier
//   in the sequence (a region change while the console ran between slots)
//   would otherwise start at allcomplete, inside the F6 that the window's
//   close starts at the download's end. pll_region's loading is high from
//   the slot's requestwrite, 4 clk_sys before cart_download, so it starts
//   nothing as region_pll returns to the PLL's region; the image's own
//   region is asked for when its console is released, on P20's mid-game
//   path, which runs F6 again after the retune. The withdrawal takes
//   daria_rgn's next value (daria_rgn_nx): on the clock where a retune
//   ends, daria_rgn's old value is the region the PLL has just left, and
//   region_pll would ask for it for one clk_sys, which a load sequence
//   that ends on that clock would turn into two more retunes (RTL-2);
// - free to follow region_select in an A78's 128-byte header, even with a
//   retune pending (RTL-1): Auto reads cart_region[0] there, which keeps
//   the last image's region (0 after a 2600 image) until byte 57 sets the
//   A78's own, so a retune asked for in the header from the stale region
//   would otherwise be held, run at the load's end, and be followed by one
//   back. pll_region starts nothing in the header: loading is high until
//   allcomplete, after the image's last byte, and the last clk_sys of a
//   download, where cart_download outlives loading, are past the header,
//   where region_pll is frozen as before. That assumes an A78 longer than
//   its 128-byte header: in one of 128 bytes or less, ioctl_addr stays
//   below 128 through those clocks, and a Region setting changed in them
//   (about 4 clk_sys) could give the back-to-back retune of the first
//   sketch (tb_region's scenario C). No real image is that short.
// So no retune is pending or under way when F6 starts (daria_rt_mask keeps
// cart_reset low while one is, and a window-close F6 follows a withdrawal),
// and none can become pending while F6 runs: no retune starts inside F6.
// daria_rgn is also bupchip's daria_pal (daria_mmio's timer rate, below):
// the region clk_sys runs at. It changes only on the clock after a retune
// ends, with the console, and so daria_mmio, still in reset.
/* verilator lint_off PROCASSINIT */
reg  daria_rgn = 1'b0;
/* verilator lint_on PROCASSINIT */
assign daria_rt_pend = region_pll != daria_rgn;
wire daria_rgn_nx  = (!pll_busy_s[1] && daria_rt_cnt == 4'd15) ? region_pll : daria_rgn;
wire daria_a78_hdr = cart_download & rgn_a78 & (ioctl_addr < 25'd128);
always @(posedge clk_sys) begin
	daria_rgn <= daria_rgn_nx;
	if (!pll_busy_s[1]) begin
		if ((cart_download | old_cart_download) & ~rgn_a78)
			region_pll <= daria_rgn_nx;
		else if (!region_pll_hold && (!daria_rt_pend || daria_a78_hdr) && !(daria_reset & daria_arm) && !ss_hold)
			region_pll <= region_select;
	end
end

// daria_fe's cart_reset mask (P20, above): pll_busy_s[1], the 4 clk_sys after
// it falls, and while a retune is pending: pll_region can start it on any
// clk_74a once no load sequence is in progress, and pll_busy_s[1] shows it
// only about 3 clk_sys later.
wire daria_rt_mask = pll_busy_s[1] | (daria_rt_cnt[3:2] == 2'b11) | daria_rt_pend;
`else
always @(posedge clk_sys)
	if (!region_pll_hold && !ss_hold)   // ss hold
		region_pll <= region_select;
`endif

wire        [15:0] core_audio_l, core_audio_r, audio_live_l, audio_live_r;
`ifdef POCKET_ATARIVOX
// The AtariVox's voice (docs/ATARIVOX.md): the SpeakJet's serial input on
// PA0 (port 2 UP) and our speech engine. It is part of the AtariVox, so it
// is there whenever the SaveKey is (use_sk) and the voice setting is not
// Off. A console reset leaves it running, as the real one, powered from the
// port; a cart load resets it.
wire vox_on = use_sk && (atarivox_setting != 2'd0);
// its reset, kept while the machine is held as the console's is (ss_rst_pend)
wire vox_reset = reset_in | cart_download | ~vox_on;
/* verilator lint_off PROCASSINIT */
reg  vox_rst_pend = 1'b0;
reg  [4:0] vox_rst_cnt = 5'd0;
/* verilator lint_on PROCASSINIT */
always @(posedge clk_sys)
	if (vox_reset && ss_hold) begin
		vox_rst_pend <= 1'b1;
		vox_rst_cnt  <= 5'd16;
	end else if (!ss_hold && vox_rst_cnt != 5'd0)
		vox_rst_cnt  <= vox_rst_cnt - 5'd1;
	else if (!ss_hold)
		vox_rst_pend <= 1'b0;
assign vox_on_f = vox_on;
wire signed [15:0] vox_sample;
atarivox atarivox (
	.ss_en  (ss_en),
	.ss_frz (ss_frz),
	.ss_si  (ss_c_sk),
	.ss_so  (ss_c_vx),
	.ss_ram (ss_ram && ss_rsel == 2'd2),
	.ss_ra  (ss_ra),
	.ss_rwe (ss_rwe),
	.ss_rd  (ss_rd),
	.ss_rq  (ss_rq_vox),
	.quiet  (vox_quiet),
	.clk    (clk_sys),
	.reset  (vox_reset | vox_rst_pend),
	.pal    (region_pll),
	.line   (PAout[0]),
	.down_n (vox_down_n),
	.sample (vox_sample)
);

// Mixed into both channels: x4 (Quiet), x8 (Normal), x16 (Loud). Speech
// peaks near +-1,700 at the default volume, the effects near +-2,900 (up to
// +-5,700 at Volume 127), against a TIA channel's 0-21,844 square wave, so
// x4 sits well under the game and x8 about level with it on hardware. Over
// 24,576 the voice rises at an eighth of the slope (a soft knee: on Loud a
// loud effect's peaks round off rather than clip; Normal stays under it
// nearly always), then is limited to +-32,767 on a +32,768 bias (the output
// filter removes the DC) while on; the sum saturates.
wire signed [19:0] vox_gain = (atarivox_setting == 2'd3) ? (20'(vox_sample) <<< 4) :
                              (atarivox_setting == 2'd2) ? (20'(vox_sample) <<< 3) : (20'(vox_sample) <<< 2);
wire signed [19:0] vox_knee = (vox_gain > 20'sd24576)  ? 20'sd24576 + ((vox_gain - 20'sd24576) >>> 3) :
                              (vox_gain < -20'sd24576) ? -20'sd24576 + ((vox_gain + 20'sd24576) >>> 3) : vox_gain;
wire signed [15:0] vox_lim  = (vox_knee > 20'sd32767) ? 16'sd32767 :
                              (vox_knee < -20'sd32767) ? -16'sd32767 : vox_knee[15:0];
wire        [17:0] vox_add  = vox_on ? 18'(18'(vox_lim) + 18'sd32768) : 18'd0;
wire        [17:0] mix_l = 18'(core_audio_l) + vox_add;
wire        [17:0] mix_r = 18'(core_audio_r) + vox_add;
assign audio_live_l = |mix_l[17:16] ? 16'hFFFF : mix_l[15:0];
assign audio_live_r = |mix_r[17:16] ? 16'hFFFF : mix_r[15:0];
`else
assign audio_live_l = core_audio_l;
assign audio_live_r = core_audio_r;
assign ss_c_vx   = ss_c_sk;
assign vox_on_f  = 1'b0;
assign vox_quiet = 1'b1;
assign ss_rq_vox = 32'd0;
`endif

// Save states: the sound holds its last sample while the machine is frozen
// or shifting (the TIA's outputs follow the shift), and goes on from it at
// the resume.
/* verilator lint_off PROCASSINIT */
reg [15:0] audio_held_l = 16'h8000, audio_held_r = 16'h8000;
/* verilator lint_on PROCASSINIT */
always @(posedge clk_sys)
	if (!ss_hold) begin
		audio_held_l <= audio_live_l;
		audio_held_r <= audio_live_r;
	end
assign AUDIO_L = ss_hold ? audio_held_l : audio_live_l;
assign AUDIO_R = ss_hold ? audio_held_r : audio_live_r;


wire VBlank_orig;
wire [7:0] core_r, core_g, core_b;

// No BIOS boots (use_bios, above, is 0): top.sv gets bypass_bios 1 and the
// wrapper's tia_mode, as the 7800 core gave it whenever no BIOS was loaded or
// Skip BIOS was on. tia_mode is 0 during a load and settles at its end while
// old_cart_download still holds the core in reset (plan O9 keeps that until
// step 4).

// SRAM side of the system module (POCKET_SRAM)
wire  [7:0] sram_c_rdata;
`ifdef POCKET_SRAM
/* verilator lint_off UNUSEDSIGNAL */
wire [17:0] cartram_addr26;                // the 2600 request (Fix B); [17] unused
/* verilator lint_on UNUSEDSIGNAL */
wire        cartram_wr26, cartram_rd26;
wire  [7:0] cartram_wrdata26;
`endif
wire        mclk1;
wire [15:0] fb_addr;
wire        fb_we, fb_active;
wire  [7:0] fb_wdata, fb_q;

Atari7800 main
(
	.ss_en        (ss_en),
	.ss_frz       (ss_frz),
	.ss_si        (ss_si),
	.ss_so        (ss_c_main),
	.ss_ram       (ss_ram && ss_rsel != 2'd2),
	.ss_rsel      (ss_rsel[0]),
	.ss_ra        (ss_ra[7:0]),
	.ss_rwe       (ss_rwe),
	.ss_rd        (ss_rd[7:0]),
	.ss_rq        (ss_rq_main),
	// Supercharger BIOS: built without it (EXTERNAL_FIRMWARE), loaded from
	// the user's file instead, its first 2 KiB.
	.fw_ar_load   (arfw_download),
	.fw_wr        (ioctl_wr & (ioctl_addr[24:11] == 0)),
	.fw_addr      (ioctl_addr[10:0]),
	.fw_data      (ioctl_dout),
	.clk_sys      (clk_sys),
	.reset        (reset_m),
`ifdef POCKET_DARIA
	.loading      (cart_download || mapper_init_busy || daria_hold),
`else
	.loading      (cart_download || mapper_init_busy),
`endif
	.pause        (pause_core),

	// Video
	.RED          (core_r),
	.GREEN        (core_g),
	.BLUE         (core_b),
	.HSync        (rgb_hs),
	.VSync        (rgb_vs),
	.HBlank       (rgb_hb),
	.VBlank       (rgb_vb),
	.VBlank_orig  (VBlank_orig),
	.ce_pix       (rgb_ce),
	.comp         (comp),
	.comp_tog     (comp_tog),
	.comp_hs      (comp_hs),
	.comp_vs      (comp_vs),
	.comp_hb      (comp_hb),
	.comp_vb      (comp_vb),
	.comp_burst_start(comp_burst_start),
	.comp_burst_len  (comp_burst_len),
	.PAL          (region_select),
	.pal_temp     (palette_temp),
	.tia_mode     (tia_mode && ~use_bios),
	.bypass_bios  (~use_bios),
	.cart_present (~(use_bios & ~cart_loaded)), // 1: no BIOS boots an empty slot
	.cpu_ce       (main_cpu_ce),

	// Audio
	.AUDIO_R      (core_audio_r),
	.AUDIO_L      (core_audio_l),

	// Cart interface
	.cart_out     (cart_download ? ioctl_dout : (cart_loaded ? cart_data_sd : cart_data_rom)),
	.cart_read    (cart_read),
	.cart_size    (cart_size),
	.cart_addr_out(cart_addr),
	.cart_din     (cart_din),

`ifdef POCKET_SRAM
	// Cartridge RAM lives in the SRAM (EXTERNAL_CARTRAM): the 2600
	// request on cartram_*26_out (Fix B)
	.cartram_data   (sram_c_rdata),
	.cartram_addr26_out   (cartram_addr26),
	.cartram_wr26_out     (cartram_wr26),
	.cartram_rd26_out     (cartram_rd26),
	.cartram_wrdata26_out (cartram_wrdata26),
	.mclk1_out      (mclk1),
	.fb_addr        (fb_addr),
	.fb_we          (fb_we),
	.fb_wdata       (fb_wdata),
	.fb_active      (fb_active),
	.fb_q           (fb_q),
`else
	// Cartridge RAM lives inside top.sv (cart_ram_tdp)
	.cartram_addr   (),
	.cartram_wr     (),
	.cartram_rd     (),
	.cartram_wrdata (),
	.cartram_data   (8'hFF),
`endif

`ifdef NO_ARM_MAPPER
`ifdef POCKET_DARIA
	// The DARIA front end (u_fe, below) in place of the ARM mapper
	.daria_a_in_o      (daria_a_in),
	.daria_pclk0_o     (daria_pclk0),
	.daria_access_o    (daria_access),
	.daria_reset_o     (daria_reset),
	.daria_fe_do_i     (daria_fe_do),
	.daria_fe_oe_i     (daria_fe_oe),
	.daria_call_busy_i (daria_call_busy),
	.daria_dma_busy_i  (daria_dma_busy),
`endif
`endif

	// ARM mapper / BupChip / DDR3 - compiled out for the Pocket
	.clk_arm          (clk_sys),
	.arm_reset        (~pll_locked),
	.mapper_load_start(~old_cart_download && cart_download),
	.mapper_load_addr (ioctl_addr),
	.mapper_load_valid(ioctl_wr && cart_download),
	.mapper_load_data (ioctl_dout),
	.mapper_load_end  (old_cart_download && ~cart_download),
	.mapper_load_wait (),
	.mapper_init_busy (mapper_init_busy),
	.fa2_nvram_request(fa2_req),
	.fa2_nvram_write  (fa2_we),
	.fa2_nvram_addr   (fa2_addr),
	.fa2_nvram_wdata  (fa2_wdata),
	.fa2_nvram_rdata  (fa2_on ? fa2_rdata : 8'hFF),
	.fa2_nvram_ready  (fa2_on ? fa2_rdy : 1'b1),
	.fa2_nvram_dirty  (),
	.ddram_clk        (),
	.ddram_addr       (),
	.ddram_burstcnt   (),
	.ddram_busy       (1'b0),
	.ddram_dout       (64'd0),
	.ddram_dout_ready (1'b0),
	.ddram_rd         (),
	.ddram_din        (),
	.ddram_be         (),
	.ddram_we         (),

	// The bus
	.AB           (bios_addr),
	.RW           (RW),
	.dout         (din),

	// TIA
	.idump        (idump),
	.ilatch       (ilatch),
	.i_out        (iout),
	.tia_en       (tia_en),
	.tia_hsync    (tia_hsync),
	.use_stereo   (stereo_tia),
	.cpu_driver   (1'b1),
	.tia_f1       (tia_f1),
	.tia_pal      (tia_pal),
	.tia_stab     (1'b0),     // MiSTer default: "smart" stabiliser, fixed 240 line window

	// RIOT
	.PAin         (PAin),
	.PBin         (PBin),
	.PAout        (PAout),
	.PBout        (PBout),
	.PAread       (PAread),

	// 2600 cart flags from detect2600
	// MiSTer's Bankswitching menu: its index is the mapper number.
	.force_bs     (run_bs),
	.mapper_revision,
	.cdf_ldx,
	.cdf_ldy,
	.cdf_fetch_offset_enable,
	.cdf_fetch_offset,
	.cdfj_entry,
	.cdfj_stack,
	.arm_audio_size_addr,
	.sc           (sc & ~a78_refused),
	.decomb       (decomb),
	.mapper       (6'd0),
	.tape_in      (2'b00),
	// Recompute the tape's checksums (MiSTer's "Fix Supercharger
	// Checksums", always on): converted images with every checksum 0
	// (Excalibur, Meteroid) then load, and a good image's are unchanged.
	.fix_sc_cs    (1'b1),

	// Palette loading (not used)
	.pal_load     (1'b0),
	.pal_addr     (10'd0),
	.pal_wr       (1'b0),
	.pal_data     (8'd0),
	.blend        (flicker_blend),
	.i_read       (i_read)
);

`ifdef POCKET_SRAM
// sram_ctrl's download port wrote the 7800 BIOS into the SRAM; there is no
// BIOS slot, so it never writes. tb_cartram's +inject forces this wire to
// place another client's SRAM access in the 6507's cycle (the s19 sweep,
// Fix B), which a constant on the port itself would not let it do.
wire sram_dl_wr = 1'b0;

sram_ctrl sram
(
	.clk          (clk_sdram),
	.clk_sys      (clk_sys),
	.sys_reset    (reset),
	.game_running (~reset & cart_loaded),
	.tia_mode     (tia_en),
	.mclk1        (mclk1),

	// The c port carried the 7800 cartridge's RAM request and the 7800
	// BIOS reads (top.sv's 7800 cartridge and BIOS path, both gone): idle.
	// sram_ctrl itself is unchanged (plan 2.1).
	.c_rd         (1'b0),
	.c_wr         (1'b0),
	.c_bios       (1'b0),
	.c_addr       (17'd0),
	.c_wdata      (8'd0),
	// the cartridge port: the 6507's (not while the chain shifts) or, while
	// frozen, the save-state controller's (ss_t_own)
	.t_rd         (ss_t_own ? ss_t_rd : (cartram_rd26 & ~ss_en)),
	.t_wr         (ss_t_own ? ss_t_wr : (cartram_wr26 & ~ss_en)),
	.t_addr       (ss_t_own ? ss_t_addr : cartram_addr26[16:0]),
	.t_wdata      (ss_t_own ? ss_t_wdata : cartram_wrdata26),
	.c_rdata      (sram_c_rdata),

	.fb_en        (fb_active),
	.fb_addr      (fb_addr),
	.fb_we        (fb_we & ~ss_hold),   // ss hold: the blended frame is kept
	.fb_wdata     (fb_wdata),
	.fb_q         (fb_q),

	.sk_req       (sk_req),
	.sk_we        (sk_ram_wr),
	.sk_addr      (sk_ram_addr),
	.sk_wdata     (sk_ram_d),
	.sk_ack       (sk_ack),
	.sk_rdata     (sk_ram_q),

	.dl_wr        (sram_dl_wr),
	.dl_addr      (ioctl_addr[13:0]),
	.dl_data      (ioctl_dout),

	.clk_74a      (clk_74a),
	.br_wr        (sk_bridge_wr),
	.br_rd        (sk_bridge_rd),
	.br_addr      (sk_bridge_addr),
	.br_wdata     (sk_bridge_din),
	.br_rdata     (sk_bridge_dout),

	.sram_a       (SRAM_A),
	.sram_dq      (SRAM_DQ),
	.sram_oe_n    (SRAM_OE_N),
	.sram_we_n    (SRAM_WE_N),
	.sram_ub_n    (SRAM_UB_N),
	.sram_lb_n    (SRAM_LB_N)
);
`else
assign SRAM_A    = 17'd0;
assign SRAM_DQ   = 16'hZZZZ;
assign SRAM_OE_N = 1'b1;
assign SRAM_WE_N = 1'b1;
assign SRAM_UB_N = 1'b1;
assign SRAM_LB_N = 1'b1;
`endif

`ifdef POCKET_BUPCHIP
//////////////////////////////  BUPCHIP  //////////////////////////////////
// ARIA (core/bupchip/, docs/BUPCHIP_CORE.md) on clk_arm. In the 7800 core it
// was also the Souper cartridge's music co-processor, with its firmware from
// the bupchip.bin slot and its assets (an A78's ARSC block) in PSRAM cram0
// die 0. Here that profile is tied off (souper_profile 0, fw_download 0: no
// bupchip.bin slot), and the capture runs in image mode only (CAP_A78 0:
// bup_capture.sv's A78 test is never true), so every file, a refused A78
// too, is an image to it, as every 2600 image already was. Inputs come from
// clk_sys registers, except pll_locked and pll_busy, which the wrapper
// synchronises.
//
// With POCKET_DARIA the CPU runs the 2600 ARM cartridges' code, in its 2600
// profile (daria_profile), as the DARIA front end's call side (u_fe,
// below): the call and return toggles, the cart RAM, front-end ROM and
// state RAM ports, the capture's cartridge window and the sample port.
// There the mapper reset (daria_mres_r) does reach it.
wire        psr_bank, psr_we, psr_hi, psr_lo, psr_re, psr_avail, psr_busy;
wire [21:0] psr_addr;
wire [15:0] psr_din, psr_dout;
`ifdef BUP_DEBUG
wire [31:0] bup_dbg_status, bup_dbg_halt_pc;
wire [110:0] bup_dbg_load;
`endif

bupchip_pocket #(.CAP_A78(1'b0)) bupchip
(
	.clk_sys       (clk_sys),
	.clk_arm       (clk_arm),
	.clk_74a       (clk_74a),
	.pll_locked    (pll_locked),
	.pll_busy      (pll_busy),
	.souper_profile(1'b0),
	.pause         (pause_core),

	.byte_valid    (ioctl_wr_any),
	.byte_hi       (ioctl_hi),
	.load_addr     (ioctl_addr),
	.load_data     (ioctl_dout),
	.load_start    (~old_cart_download && cart_download),
	.load_end      (old_cart_download && ~cart_download),
	.fw_download   (1'b0),

	// The Souper profile's command and audio (7800 only): none
	.cmd_valid     (1'b0),
	.cmd_data      (8'd0),
	/* verilator lint_off PINCONNECTEMPTY */
	.audio_l       (),
	.audio_r       (),
	/* verilator lint_on PINCONNECTEMPTY */

	.psram_bank_sel        (psr_bank),
	.psram_addr            (psr_addr),
	.psram_write_en        (psr_we),
	.psram_data_in         (psr_din),
	.psram_write_high_byte (psr_hi),
	.psram_write_low_byte  (psr_lo),
	.psram_read_en         (psr_re),
	.psram_read_avail      (psr_avail),
	.psram_data_out        (psr_dout),
	.psram_busy            (psr_busy)
`ifdef POCKET_DARIA
	,
	.daria_profile  (daria_profile),
	.daria_ram32    (daria_ram32_r),
	.daria_pal      (daria_rgn),      // timer 1's rate: the region clk_sys runs at
	.daria_mreset   (daria_mres_r),
	.daria_call_tog (daria_call_tog),
	.daria_ret_tog  (daria_ret_tog),
	.daria_ready    (daria_ready),
	/* verilator lint_off PINCONNECTEMPTY */
	.daria_halted   (),               // open: the overlay shows the halt from dbg_status
	/* verilator lint_on PINCONNECTEMPTY */
	.daria_stb_addr (daria_stb_addr),
	.daria_stb_we   (daria_stb_we & daria_we_ok),
	.daria_stb_be   (daria_stb_be),
	.daria_stb_wd   (daria_stb_wd),
	.daria_stb_q    (daria_stb_q),
	.daria_crb_addr (daria_crb_addr),
	.daria_crb_we   (daria_crb_we & daria_we_ok),
	.daria_crb_be   (daria_crb_be),
	.daria_crb_wd   (daria_crb_wd),
	.daria_crb_q    (daria_crb_q),
	.daria_fea_addr (daria_fea_addr),
	.daria_fea_q    (daria_fea_q),
	.daria_feb_addr (daria_feb_addr),
	.daria_feb_q    (daria_feb_q),
	.daria_cart_win (daria_cart_win),
	.daria_smp_req  (daria_smp_req),
	.daria_smp_addr (daria_smp_addr),
	.daria_smp_ack  (daria_smp_ack),
	.daria_smp_data (daria_smp_data)
`endif
`ifdef BUP_DEBUG
	,
	.dbg_status    (bup_dbg_status),
	.dbg_halt_pc   (bup_dbg_halt_pc),
	.dbg_load      (bup_dbg_load)
`endif
);

`ifdef POCKET_DARIA
// The DARIA front end (docs/daria_fe/design.md): the 6507 side of DPC+ and
// the CDF family, in place of upstream's ARM mapper, beside cart2600 in
// top.sv (its byte, output enable and busys go back there), with its
// memories in the BupChip (daria_mem) and its calls run by the BupChip's
// CPU. clk_sys, but for its guard's one clk_arm flop.
//
// cart_reset is top.sv's effective_reset, masked while a retune is under way
// or pending (daria_rt_mask, P20, above): a retune never starts F6,
// nor runs into one; F6 runs once, when the retune ends. init_busy
// reaches the console reset and .loading through daria_hold (P6). The
// bench hooks are tied off; dbg_locked and dbg_unlock are for step 8's
// BUP_DEBUG overlay and the benches (P22).
daria_fe u_fe
(
	.clk_sys         (clk_sys),
	.clk_arm         (clk_arm),
	.cart_reset      (daria_reset & ~daria_rt_mask & ~ss_hold),   // ss hold: DARIA is refused (v1)
	.pause           (pause_core | ss_hold),
	.a_in            (daria_a_in),
	.d_in            (din),
	.rw              (RW),
	.pclk1           (daria_pclk1),
	.pclk0           (daria_pclk0),
	.access          (daria_access & ~ss_hold),
	.scheme          (daria_scheme),
	.revision        (mapper_revision),
	.cdf_ldx         (cdf_ldx),
	.cdf_ldy         (cdf_ldy),
	.fetch_off_en    (cdf_fetch_offset_enable),
	.fetch_off       (cdf_fetch_offset),
	.cdfj_entry      (cdfj_entry),
	.cdfj_stack      (cdfj_stack),
	.audio_size_addr (arm_audio_size_addr),
	.rom_size        (cart_size),
	.ram32           (daria_ram32),
	.load_start      (~old_cart_download && cart_download),
	.load_end        (old_cart_download && ~cart_download),
	.cart_win        (daria_cart_win),
	.cpu_ready       (daria_ready),
	.ret_tog         (daria_ret_tog),
	.call_tog        (daria_call_tog),
	.smp_req         (daria_smp_req),
	.smp_addr        (daria_smp_addr),
	.smp_ack         (daria_smp_ack),
	.smp_data        (daria_smp_data),
	.fe_do           (daria_fe_do),
	.fe_oe           (daria_fe_oe),
	.arm_call_busy   (daria_call_busy),
	.arm_dma_busy    (daria_dma_busy),
	.init_busy       (daria_init_busy),
	.fea_addr        (daria_fea_addr),
	.fea_q           (daria_fea_q),
	.feb_addr        (daria_feb_addr),
	.feb_q           (daria_feb_q),
	.crb_addr        (daria_crb_addr),
	.crb_we          (daria_crb_we),
	.crb_be          (daria_crb_be),
	.crb_wd          (daria_crb_wd),
	.crb_q           (daria_crb_q),
	.stb_addr        (daria_stb_addr),
	.stb_we          (daria_stb_we),
	.stb_be          (daria_stb_be),
	.stb_wd          (daria_stb_wd),
	.stb_q           (daria_stb_q),
	.hk_en           (1'b0),
	.hk_stb          (1'b0),
	.hk_ret          (192'd0),
`ifdef BUP_DEBUG
	.dbg_locked      (daria_dbg_locked),  // the DARIA status overlay (below)
	.dbg_unlock      (daria_dbg_unlock)
`else
	/* verilator lint_off PINCONNECTEMPTY */
	.dbg_locked      (),
	.dbg_unlock      ()
	/* verilator lint_on PINCONNECTEMPTY */
`endif
);
`endif

// agg23's controller (pocket_utils/psram.sv, unmodified). Every count in it
// is a minimum time, and slower settings break its state machine
// (docs/BUPCHIP_CORE.md, "Controller"). CLOCK_SPEED is 28.636364 with
// clk_arm at 2 x clk_sys, 5 clk_arm per halfword. With POCKET_DARIA clk_arm
// is VCO/18, 38.18 MHz, where one clock from oe_n to the sample (26.2 ns) is
// short of the part's output-enable access with the pad delays (about 27 ns,
// an estimate), so CLOCK_SPEED is 50.0: two clocks there, 6 clk_arm per
// halfword (docs/DARIA_CORE.md 7.4;
// docs/daria_step7/plan.md P18, which tb_load checks by the parameter).
`ifdef POCKET_DARIA
psram #(.CLOCK_SPEED(50.0)) bup_psram
`else
psram #(.CLOCK_SPEED(28.636364)) bup_psram
`endif
(
	.clk             (clk_arm),
	.bank_sel        (psr_bank),
	.addr            (psr_addr),
	.write_en        (psr_we),
	.data_in         (psr_din),
	.write_high_byte (psr_hi),
	.write_low_byte  (psr_lo),
	.read_en         (psr_re),
	.read_avail      (psr_avail),
	.data_out        (psr_dout),
	.busy            (psr_busy),
	.cram_a          (cram0_a),
	.cram_dq         (cram0_dq),
	.cram_wait       (cram0_wait),
	.cram_clk        (cram0_clk),
	.cram_adv_n      (cram0_adv_n),
	.cram_cre        (cram0_cre),
	.cram_ce0_n      (cram0_ce0_n),
	.cram_ce1_n      (cram0_ce1_n),
	.cram_oe_n       (cram0_oe_n),
	.cram_we_n       (cram0_we_n),
	.cram_ub_n       (cram0_ub_n),
	.cram_lb_n       (cram0_lb_n)
);

`ifdef BUP_DEBUG
`ifdef POCKET_DARIA
// DARIA's counts for the status overlay: calls, late calls, the guard's lock
// and unlocks, from the 6507's bus (top.sv's AB, RW and write byte, with the
// RIOT's clock enable and reset), daria_fe's call side and its P22 exports.
// daria_dbg_status, in bup_status_osd.sv, has the rules. Hardware test
// builds only; nothing else reads them.
wire [48:0] daria_dstat;
daria_dbg_status u_dstat
(
	.clk       (clk_sys),
	.rst       (daria_reset),       // top.sv's effective_reset, the RIOT's reset
	.ce        (daria_pclk0),       // the RIOT's clock enable
	.ab        (bios_addr),         // top.sv's AB
	.rw        (RW),
	.db_w      (din),               // top.sv's write_DB
	.call_busy (daria_call_busy),
	.call_tog  (daria_call_tog),
	.g_locked  (daria_dbg_locked),
	.g_unlock  (daria_dbg_unlock),
	.dstat     (daria_dstat)
);
`endif

// Hardware test builds: DARIA's status over the picture's top-left corner
// while a 2600 ARM cartridge runs (bup_status_osd.sv; its Souper status,
// the 7800 core's, is never on).
bup_status_osd bup_osd
(
	.clk     (clk_sys),
	.en      (1'b0),
	.status  (bup_dbg_status),
	.halt_pc (bup_dbg_halt_pc),
	.load    (bup_dbg_load),
`ifdef POCKET_DARIA
	.daria   (daria_profile),
	.dstat   (daria_dstat),
`else
	.daria   (1'b0),
	.dstat   (49'd0),
`endif
	.ce_pix  (rgb_ce),
	.hblank  (rgb_hb),
	.vblank  (rgb_vb),
	.r_in    (pic_r),
	.g_in    (pic_g),
	.b_in    (pic_b),
	.r_out   (rgb_r),
	.g_out   (rgb_g),
	.b_out   (rgb_b)
);
`else
assign rgb_r = pic_r;
assign rgb_g = pic_g;
assign rgb_b = pic_b;
`endif
`else
assign rgb_r = pic_r;
assign rgb_g = pic_g;
assign rgb_b = pic_b;
`endif

// Composite video (the Palette setting's Composite choices), as in the 7800
// core (openFPGA-7800 2.2.6): top.sv's composite_out, upstream's model of
// the console's output stage on the TIA's colour codes, through upstream's
// TV decoder, composite_decoder, as MiSTer's video_mixer_plus runs it with
// its default options (Smear 1, AGC on, Comb off). Fringes and softening as
// a TV gives them; the TIA's pixel is a whole colour cycle, so there is no
// artifact colour from one-pixel patterns as on MARIA.
//
// One sample per clk_sys (4 x the colour subcarrier), four per TIA pixel;
// the scaler slot is 160 wide, so each pixel sent is the mean of its four,
// counted from the end of HBlank. NTSC only: composite_out and the decoder
// are built for the NTSC subcarrier (PAL keeps RGB), and only while the TIA
// runs (tia_en; the console is in reset otherwise). The composite signal is
// built from the TIA's codes, so Flicker Blend and De-comb, which work on
// the RGB picture, do not reach it.
reg         comp_tog_d = 1'b0;
always @(posedge clk_sys) comp_tog_d <= comp_tog;

wire  [7:0] cd_r, cd_g, cd_b;
wire        cd_ce, cd_hs, cd_vs, cd_hb, cd_vb;
composite_decoder #(.SPC(4)) comp_dec
(
	.clk         (clk_sys),
	.ce          (comp_tog ^ comp_tog_d),
	.comp        (comp),
	.hs_in       (comp_hs),
	.vs_in       (comp_vs),
	.hb_in       (comp_hb),
	.vb_in       (comp_vb),
	.burst_start (comp_burst_start),
	.burst_len   (comp_burst_len),
	.sat         (8'd128),
	.hue         (8'd0),
	.smear       (4'd1),
	.luma_delay  (4'd2),
	.setup       (16'sd0),
	.luma_gain   (16'd2857),
	.agc_en      (1'b1),
	.comb_en     (1'b0),
	.ce_out      (cd_ce),
	.hs_out      (cd_hs),
	.vs_out      (cd_vs),
	.hb_out      (cd_hb),
	.vb_out      (cd_vb),
	.r_out       (cd_r),
	.g_out       (cd_g),
	.b_out       (cd_b)
);

// The light gun's crosshair, moved to where the decoded picture is. The
// decoded picture's HBlank trails the RGB one by 12 clk_sys on the TIA
// (openFPGA-7800's tb_load +composite measures it); the crosshair is taken
// one clk_sys before the pixel it lands on is registered, so 11 here.
localparam integer COMP_GUN_DELAY = 11;
reg [COMP_GUN_DELAY-1:0] gun_dly = '0;
always @(posedge clk_sys) gun_dly <= {gun_dly[COMP_GUN_DELAY-2:0], gun_en & gun_target};

wire       use_comp = composite && ~video_pal_o && tia_en;
reg  [1:0] comp_ph = 2'd0;
reg  [9:0] comp_sr = 10'd0, comp_sg = 10'd0, comp_sb = 10'd0;
reg  [7:0] comp_r = 8'd0, comp_g = 8'd0, comp_b = 8'd0;
reg        comp_hso = 1'b0, comp_vso = 1'b0, comp_hbo = 1'b1, comp_vbo = 1'b1, comp_ce = 1'b0;
wire [9:0] comp_nr = (comp_ph == 2'd0 ? 10'd0 : comp_sr) + {2'd0, cd_r};
wire [9:0] comp_ng = (comp_ph == 2'd0 ? 10'd0 : comp_sg) + {2'd0, cd_g};
wire [9:0] comp_nb = (comp_ph == 2'd0 ? 10'd0 : comp_sb) + {2'd0, cd_b};
always @(posedge clk_sys) begin
	comp_ce <= 1'b0;
	if (cd_ce) begin
		comp_hso <= cd_hs;
		comp_vso <= cd_vs;
		comp_hbo <= cd_hb;
		comp_vbo <= cd_vb;
		comp_sr  <= comp_nr;
		comp_sg  <= comp_ng;
		comp_sb  <= comp_nb;
		comp_ph  <= (cd_hb || comp_ph == 2'd3) ? 2'd0 : comp_ph + 2'd1;
		if (!cd_hb && comp_ph == 2'd3) begin
			comp_ce <= 1'b1;
			if (gun_dly[COMP_GUN_DELAY-1]) begin
				comp_r <= 8'd255; comp_g <= 8'd0; comp_b <= 8'd0;
			end else begin
				comp_r <= comp_nr[9:2]; comp_g <= comp_ng[9:2]; comp_b <= comp_nb[9:2];
			end
		end
	end
end

wire vid_hs = use_comp ? comp_hso : rgb_hs;
wire vid_vs = use_comp ? comp_vso : rgb_vs;
wire vid_hb = use_comp ? comp_hbo : rgb_hb;
wire vid_vb = use_comp ? comp_vbo : rgb_vb;
wire vid_ce = use_comp ? comp_ce  : rgb_ce;

////////////////////////////  SAVE STATES  ////////////////////////////////
// docs/SAVESTATE.md; a26_ss_ctl.sv, ss_raster.sv. While the machine is held the Pocket gets
// the substitute raster's sync and a black picture.
wire ss_resume_ok;
ss_raster ss_rast
(
	.clk       (clk_sys),
	.hold      (ss_hold),
	.hs        (vid_hs),
	.vs        (vid_vs),
	.hb        (vid_hb),
	.vb        (vid_vb),
	.ce        (vid_ce),
	.o_hs      (HSync),
	.o_vs      (VSync),
	.o_hb      (HBlank),
	.o_vb      (VBlank),
	.o_ce      (ce_pix),
	.resume_ok (ss_resume_ok)
);
assign R = ss_hold ? 8'd0 : use_comp ? comp_r : rgb_r;
assign G = ss_hold ? 8'd0 : use_comp ? comp_g : rgb_g;
assign B = ss_hold ? 8'd0 : use_comp ? comp_b : rgb_b;

// The cartridge image's CRC32 (zlib's), over every byte the loader writes,
// for the blob's header: a state is tied to its image.
function automatic [31:0] crc32_byte(input [31:0] c, input [7:0] b);
	reg [31:0] x;
	integer k;
	begin
		x = c ^ {24'd0, b};
		for (k = 0; k < 8; k = k + 1)
			x = x[0] ? (x >> 1) ^ 32'hEDB88320 : x >> 1;
		crc32_byte = x;
	end
endfunction
/* verilator lint_off PROCASSINIT */
reg [31:0] cart_crc_r = 32'hFFFFFFFF, cart_crc = 32'd0;
reg        cart_crc_ok = 1'b0;
/* verilator lint_on PROCASSINIT */
wire [31:0] cart_crc_base = (~old_cart_download && cart_download) ? 32'hFFFFFFFF : cart_crc_r;
always @(posedge clk_sys) begin
	if (cart_download) begin
		cart_crc_r  <= (ioctl_wr) ? crc32_byte(cart_crc_base, ioctl_dout) : cart_crc_base;
		cart_crc_ok <= 1'b0;
	end else if (old_cart_download) begin
		cart_crc    <= ~cart_crc_r;
		cart_crc_ok <= 1'b1;
	end
end

// What a save waits for (SAVESTATE.md 2.1): no SaveKey RAM access, no FA2
// flash copy (its requests come a few clocks apart: none for 8 clocks), the
// AtariVox silent.
/* verilator lint_off PROCASSINIT */
reg  [3:0] fa2_quiet_cnt = 4'd0;
/* verilator lint_on PROCASSINIT */
always @(posedge clk_sys)
	fa2_quiet_cnt <= fa2_req ? 4'd0 : (fa2_quiet_cnt[3] ? fa2_quiet_cnt : fa2_quiet_cnt + 4'd1);
`ifdef POCKET_SRAM
wire sk_idle = !sk_pend && !sk_ram_rd && !sk_ram_wr;
`else
wire sk_idle = !sk_ram_rd && !sk_ram_wr;
`endif
wire ss_quiet = sk_idle && fa2_quiet_cnt[3] && vox_quiet;

// Refused in v1 (SAVESTATE.md 4): DPC+ and the CDF family (DARIA, 21 and
// 23), the Supercharger (15), BUS (24), the bad game screen (32: ELF, a
// refused A78) and no image at all.
wire ss_refuse = a78_refused || !tia_mode || run_bs == 6'd21 || run_bs == 6'd23 ||
                 run_bs == 6'd15 || run_bs == 6'd24 || run_bs == 6'd32;

a26_ss_ctl ss_ctl
(
	.clk_74a              (clk_74a),
	.bridge_addr          (ss_bridge_addr),
	.bridge_rd            (ss_bridge_rd),
	.bridge_wr            (ss_bridge_wr),
	.bridge_wr_data       (ss_bridge_wr_data),
	.bridge_rd_data       (ss_bridge_rd_data),
	.savestate_start      (savestate_start),
	.savestate_start_ack  (savestate_start_ack),
	.savestate_start_busy (savestate_start_busy),
	.savestate_start_ok   (savestate_start_ok),
	.savestate_start_err  (savestate_start_err),
	.savestate_load       (savestate_load),
	.savestate_load_ack   (savestate_load_ack),
	.savestate_load_busy  (savestate_load_busy),
	.savestate_load_ok    (savestate_load_ok),
	.savestate_load_err   (savestate_load_err),
	.osnotify_inmenu      (osnotify_inmenu),
	.pause_en             (pause_in_menu),

	.clk                  (clk_sys),
	.mreset               (reset),
	.cart_ready           (tia_mode && cart_crc_ok),
	.refuse               (ss_refuse),
	.cpu_ce               (main_cpu_ce),
	.vsync                (rgb_vs),
	.quiet                (ss_quiet),
	.resume_ok            (ss_resume_ok),
	.cart_crc             (cart_crc),
	.cart_len             (cart_size),
	.mapper_word          ({17'd0, mapper_revision, 3'd0, sc & ~a78_refused, 2'd0, run_bs}),
	.flags_word           ({15'd0, |bs_override, 5'd0, port2_input, 1'b0, port1_input, 1'b0, vox_on_f, use_sk, region_pll}),

	.frz                  (ss_frz),
	.ss_en                (ss_en),
	.ss_si                (ss_si),
	.ss_so                (ss_c_end),
	.ss_ram               (ss_ram),
	.ss_rsel              (ss_rsel),
	.ss_ra                (ss_ra),
	.ss_rwe               (ss_rwe),
	.ss_rd                (ss_rd),
	.ss_rq8               (ss_rq_main),
	.ss_rq32              (ss_rq_vox),
	.t_own                (ss_t_own),
	.t_rd                 (ss_t_rd),
	.t_wr                 (ss_t_wr),
	.t_addr               (ss_t_addr),
	.t_wdata              (ss_t_wdata),
	.t_rdata              (sram_c_rdata)
);

assign tia_mode_o = tia_en;
assign is_pal_o = region_pll;
// MARIA's frame follows region_select (274 visible lines for PAL, 224 NTSC).
// A 2600 image's window follows the TIA's own region measurement (288 / 240),
// which is what the stabiliser uses, whatever the Region setting says.
// (Held while the machine is: the scaler slot stays.)
wire video_pal_live = tia_mode ? tia_pal : region_select;
/* verilator lint_off PROCASSINIT */
reg  video_pal_held = 1'b0;
/* verilator lint_on PROCASSINIT */
always @(posedge clk_sys) if (!ss_hold) video_pal_held <= video_pal_live;
assign video_pal_o = ss_hold ? video_pal_held : video_pal_live;

endmodule


// Save RAM for a Pocket save slot: bytes for the console, 32 bit words for
// the APF bridge. Four byte lanes of 2^WORD_ADDR_BITS bytes each, one per
// byte of a word, each a true dual port, dual clock RAM, so the bridge reads
// or writes a whole word in one cycle. Used for the HSC (2 KiB) and the
// SaveKey (32 KiB).
//
// Bridge reads have a one-transaction lag: the host samples dout_b a few
// cycles into a read, then pulses rd_b, and expects to have sampled the word
// latched at the previous strobe (core_bridge_cmd and agg23's data_unloader
// behave the same way). Answering with the current address instead shifted
// every saved word by one: HSC saves from 2.0.2/2.0.3 came out rotated by four
// bytes. The latch lives here so every save slot gets it.
module save_ram_dp #(
	parameter WORD_ADDR_BITS = 9,
	// 8'hFF: store bytes inverted, so the RAM's power-up zeros read as $FF.
	// A new SaveKey file then starts blank the way a real EEPROM does.
	parameter [7:0] BLANK = 8'h00
) (
	input  wire                        clk_a,
	input  wire [WORD_ADDR_BITS+1:0]   addr_a,
	input  wire  [7:0]                 din_a,
	input  wire                        we_a,
	output wire  [7:0]                 dout_a,

	input  wire                        clk_b,
	input  wire [WORD_ADDR_BITS-1:0]   addr_b,
	input  wire [31:0]                 din_b,
	input  wire                        we_b,
	input  wire                        rd_b,
	output reg  [31:0]                 dout_b
);
	// Power-up values. Quartus ignores an initializer on an output port
	// declaration and, with Power-Up Don't Care, may pick either level.
	initial dout_b = 32'd0;
	localparam WORDS = 1 << WORD_ADDR_BITS;

	wire [7:0]  lane_q [4];
	wire [31:0] word_q;
	reg  [1:0]  lane_a;

	always @(posedge clk_a) lane_a <= addr_a[1:0];
	assign dout_a = lane_q[lane_a] ^ BLANK;

	always @(posedge clk_b)
		if (rd_b)
			dout_b <= word_q ^ {4{BLANK}};

	genvar i;
	generate
		for (i = 0; i < 4; i = i + 1) begin : lane
			altsyncram #(
				.operation_mode                 ("BIDIR_DUAL_PORT"),
				.width_a                        (8),
				.widthad_a                      (WORD_ADDR_BITS),
				.numwords_a                     (WORDS),
				.width_b                        (8),
				.widthad_b                      (WORD_ADDR_BITS),
				.numwords_b                     (WORDS),
				.outdata_reg_a                  ("UNREGISTERED"),
				.outdata_reg_b                  ("UNREGISTERED"),
				.address_reg_b                  ("CLOCK1"),
				.indata_reg_b                   ("CLOCK1"),
				.wrcontrol_wraddress_reg_b      ("CLOCK1"),
				.clock_enable_input_a           ("BYPASS"),
				.clock_enable_input_b           ("BYPASS"),
				.clock_enable_output_a          ("BYPASS"),
				.clock_enable_output_b          ("BYPASS"),
				.power_up_uninitialized         ("FALSE"),
				.read_during_write_mode_port_a  ("NEW_DATA_NO_NBE_READ"),
				.read_during_write_mode_port_b  ("NEW_DATA_NO_NBE_READ"),
				.intended_device_family         ("Cyclone V"),
				.lpm_type                       ("altsyncram")
			) ram (
				.clock0    (clk_a),
				.address_a (addr_a[WORD_ADDR_BITS+1:2]),
				.data_a    (din_a ^ BLANK),
				.wren_a    (we_a && addr_a[1:0] == i),
				.q_a       (lane_q[i]),

				.clock1    (clk_b),
				.address_b (addr_b),
				.data_b    (din_b[31 - 8*i -: 8] ^ BLANK),
				.wren_b    (we_b),
				.q_b       (word_q[31 - 8*i -: 8]),

				.aclr0 (1'b0), .aclr1 (1'b0),
				.addressstall_a (1'b0), .addressstall_b (1'b0),
				.byteena_a (1'b1), .byteena_b (1'b1),
				.clocken0 (1'b1), .clocken1 (1'b1), .clocken2 (1'b1), .clocken3 (1'b1),
				.rden_a (1'b1), .rden_b (1'b1),
				.eccstatus ()
			);
		end
	endgenerate
endmodule
