#!/usr/bin/env python3
"""The AtariVox speech engine: its instruction set, an assembler and a
clock-accurate emulator (docs/ATARIVOX.md, "The engine").

The engine is a small processor built for the job, so that the FPGA spends
block RAM and a multiplier rather than logic: 128 registers of 32 bits (r0
reads 0) with 896 more words of data memory in the same block RAM, one
27 x 27 multiplier, a 20,480 x 20-bit data ROM (the sine table, the tables
and the sounds' plans, vox_rom2.py) and a 5,120 x 42-bit instruction ROM (a 13-bit program counter).
Every instruction takes 4 clk_sys cycles. One program (voxsrc.py, compiled
by voxc.py) does both jobs: it plans each sound and computes the samples.

Instruction word (42 bits):
  [41:37] op  [36:30] d  [29:23] a  [22:16] b  [15:0] imm

  add  d,a,b      d = a + b              sub  d,a,b   d = a - b
  and  d,a,b      or / xor likewise      addi d,a,imm d = a + sext(imm)
  andi d,a,imm    d = a & zext(imm)      ori  d,a,imm d = a | zext(imm)
  lui  d,imm      d = imm << 16
  mul  d,a,b,sh   d = (sext27(a) * sext27(b)) >>> sh, sh in 0, 7, 12, 16
                  (imm[1:0] selects it); the low 32 bits
  muli d,a,k,sh   the same with a constant: k is imm, sign-extended when
                  the b field's bit 2 is set (k -32768..65535), and the b
                  field's bits 1-0 select the shift
  hi12 d,a        d = a[31:20]
  sin  d,a        d = rom[a[30:22]]: half a sine period; the program
                  negates it when a[31] is set
  ldr  d,a,imm    d = rom[a + imm] (zero-extended)   ldrs: sign-extended
  ldm  d,a,imm    d = mem[a + imm]       stm  b,a,imm  mem[a + imm] = b
  beq / bne / blt / bge / bltu  a,b,target
  jal  d,target   d = pc + 1, pc = target
  jr   a          pc = a
  in   d,port     out port,a

mem[] is the register file's block RAM: words 0-127 are r0-r127, 128-1023 data.
Ports: in 0 = status (bit 0 the output FIFO has room for two samples, bit 1
power on (serial control W), bit 2 abort, bit 3 say "Ready", bit 4 hold
(S..T, as it is), bit 5 clear (R), bit 6 a volume written (in 5 gives it);
reading clears all but 0 and 4), in 1 = the next
FIFO byte (reading pops it), in 2 and in 6 = two 32-bit xorshifts (13, 17,
5; each read steps its own and returns its top 16 bits less 32768), in 3 =
the bytes in the FIFO, in 4 = the FIFO byte at the peek index (-1 past the
last); out 0 = a sample into the output FIFO (16 deep, one read at every
tick): the value shifted right by one and saturated to 16 bits; out 1 = the
peek index.

MIT licence, as the rest of the Pocket port's own code.
"""
import re
import sys

OPS = ["add", "sub", "and", "or", "xor", "addi", "andi", "ori", "lui", "mul", "hi12", "sin",
       "ldr", "ldrs", "ldm", "stm", "beq", "bne", "blt", "bge", "bltu", "jal", "jr", "in", "out", "muli"]
OP = {n: i for i, n in enumerate(OPS)}
SHIFTS = [0, 7, 12, 16]
M32 = 0xFFFFFFFF
CLK_PER_INSTR = 4
ROM_WORDS = 20480
IROM_WORDS = 5120                  # the program ROM (avox_irom); the program counter has 13 bits
PC_MASK = 8191
MEM_WORDS = 1024
NREGS = 128
IW_BITS = 42
OUT_DEPTH = 16
RNG_SEED, RNG2_SEED = 0x2545F491, 0x9E3779B9


def s32(x):
    x &= M32
    return x - (1 << 32) if x & 0x80000000 else x


def sx(x, bits):
    x &= (1 << bits) - 1
    return x - (1 << bits) if x >> (bits - 1) else x


# ---------------------------------------------------------------- assembler
class AsmError(Exception):
    pass


def assemble(text, consts=None):
    """Two passes. Returns (words, labels, regs, lines)."""
    regs = {"r0": 0, "zero": 0}
    equ = dict(consts or {})
    labels = {}
    prog = []                                     # (line_no, mnemonic, args)

    def value(tok, line):
        tok = tok.strip()
        if tok in labels:
            return labels[tok]
        if tok in equ:
            return equ[tok]
        try:
            return eval(tok, {"__builtins__": {}}, {**equ, **labels})
        except Exception as e:
            raise AsmError(f"line {line}: bad value {tok!r}: {e}")

    lines = text.splitlines()
    for no, raw in enumerate(lines, 1):
        s = raw.split(";")[0].strip()
        if not s:
            continue
        m = re.match(r"^\.reg\s+(\w+)\s+(\d+)$", s)
        if m:
            regs[m.group(1)] = int(m.group(2))
            continue
        m = re.match(r"^\.equ\s+(\w+)\s+(.+)$", s)
        if m:
            equ[m.group(1)] = value(m.group(2), no)
            continue
        while True:
            m = re.match(r"^(\w+):\s*(.*)$", s)
            if not m:
                break
            if m.group(1) in labels:
                raise AsmError(f"line {no}: label {m.group(1)} twice")
            labels[m.group(1)] = len(prog)
            s = m.group(2).strip()
        if not s:
            continue
        parts = s.split(None, 1)
        mn = parts[0].lower()
        args = [a.strip() for a in parts[1].split(",")] if len(parts) > 1 else []
        n = 2 if mn == "li" else 1
        for k in range(n):
            prog.append((no, mn, args, k))

    def reg(tok, line):
        tok = tok.strip()
        if tok not in regs:
            m = re.match(r"^r(\d+)$", tok)
            if m and int(m.group(1)) < NREGS:
                return int(m.group(1))
            raise AsmError(f"line {line}: unknown register {tok!r}")
        return regs[tok]

    words = []
    for pc, (no, mn, a, k) in enumerate(prog):
        d = ra = rb = imm = 0
        op = mn
        try:
            if mn == "li":                        # two words: lui + ori
                v = value(a[1], no) & M32
                if k == 0:
                    op, d, imm = "lui", reg(a[0], no), v >> 16
                else:
                    op, d, ra, imm = "ori", reg(a[0], no), reg(a[0], no), v & 0xFFFF
            elif mn == "mov":
                op, d, ra = "add", reg(a[0], no), reg(a[1], no)
            elif mn == "nop":
                op = "add"
            elif mn == "j":
                op, imm = "jal", value(a[0], no)
            elif mn in ("add", "sub", "and", "or", "xor"):
                d, ra, rb = reg(a[0], no), reg(a[1], no), reg(a[2], no)
            elif mn in ("addi", "andi", "ori", "ldr", "ldrs", "ldm"):
                d, ra, imm = reg(a[0], no), reg(a[1], no), value(a[2], no)
            elif mn == "stm":
                rb, ra, imm = reg(a[0], no), reg(a[1], no), value(a[2], no)
            elif mn == "lui":
                d, imm = reg(a[0], no), value(a[1], no)
            elif mn == "muli":
                d, ra = reg(a[0], no), reg(a[1], no)
                k = value(a[2], no)
                sh = value(a[3], no) if len(a) > 3 else 0
                if sh not in SHIFTS:
                    raise AsmError(f"line {no}: mul shift {sh} not in {SHIFTS}")
                if not -32768 <= k <= 65535:
                    raise AsmError(f"line {no}: muli constant {k} out of range")
                rb = SHIFTS.index(sh) | (4 if k < 0 else 0)
                imm = k & 0xFFFF
            elif mn == "mul":
                d, ra, rb = reg(a[0], no), reg(a[1], no), reg(a[2], no)
                sh = value(a[3], no) if len(a) > 3 else 0
                if sh not in SHIFTS:
                    raise AsmError(f"line {no}: mul shift {sh} not in {SHIFTS}")
                imm = SHIFTS.index(sh)
            elif mn in ("hi12", "sin"):
                d, ra = reg(a[0], no), reg(a[1], no)
            elif mn in ("beq", "bne", "blt", "bge", "bltu"):
                ra, rb, imm = reg(a[0], no), reg(a[1], no), value(a[2], no)
            elif mn == "jal":
                d, imm = reg(a[0], no), value(a[1], no)
            elif mn == "jr":
                ra = reg(a[0], no)
            elif mn == "in":
                d, imm = reg(a[0], no), value(a[1], no)
            elif mn == "out":
                imm, ra = value(a[0], no), reg(a[1], no)
            else:
                raise AsmError(f"line {no}: unknown instruction {mn!r}")
        except IndexError:
            raise AsmError(f"line {no}: too few operands for {mn}")
        if op in ("addi", "ldr", "ldrs", "ldm", "stm", "muli"):
            if not -32768 <= imm <= 65535:
                raise AsmError(f"line {no}: immediate {imm} out of range")
        elif not 0 <= imm <= 65535:
            raise AsmError(f"line {no}: immediate {imm} out of range")
        if d == 0 and op not in ("add", "jal", "out", "stm", "beq", "bne", "blt", "bge", "bltu", "jr") \
                and mn not in ("nop",):
            raise AsmError(f"line {no}: writes r0")
        words.append((OP[op] << 37) | (d << 30) | (ra << 23) | (rb << 16) | (imm & 0xFFFF))
    if len(words) > IROM_WORDS:
        raise AsmError(f"program has {len(words)} words, more than {IROM_WORDS}")
    return words, labels, regs, prog


# ---------------------------------------------------------------- emulator
def _xs(x):
    x ^= (x << 13) & M32
    x ^= x >> 17
    x ^= (x << 5) & M32
    return x


class Engine:
    """Clock-accurate: instruction i starts at clock 4i. At every clock where
    the tick divider wraps the output FIFO gives up a sample (or, empty,
    the last one again: an underrun). Bytes reach the FIFO at given clocks
    (push(clk, byte)); an instruction sees what happened up to the clock
    before its last."""

    def __init__(self, words, rom, div=892):
        self.iw = words
        self.rom = rom
        self.div = div
        self.mem = [0] * MEM_WORDS
        self.pc = 0
        self.clk = 0
        self.abort = 0
        self.ready = 0
        self.clear = 0
        self.power = 0
        self.volf = 0
        self.vol = 0
        self.hold = 0
        self.fifo = []
        self.fifo_clk = []        # the clock each byte arrived
        self.events = []          # (clk, kind, value), sorted: "byte", "abort", "ready", "clear", "power", "vol", "hold"
        self.rng, self.rng2 = RNG_SEED, RNG2_SEED
        self.peek = 0
        self.ofifo = []
        self.last = 0
        self.out = []             # (clk, sample) at every tick
        self.icount = 0
        self.missed = 0           # ticks with the output FIFO empty
        self.dropped = 0          # samples written to a full output FIFO
        self.pushed = []          # every sample written (out 0)
        self.missed_playing = 0   # missed after the first sample was written

    def push_now(self, byte):
        """A byte into the FIFO now, seen from the next instruction."""
        self.schedule(self.clk - 1, "byte", byte)
        self._advance(self.clk - 1)

    def schedule(self, clk, kind, value=0):
        self.events.append((clk, kind, value))
        self.events.sort(key=lambda e: e[0])

    def _ticks(self, c0, c1):
        """The clocks in c0..c1 where the divider wraps (it counts 0..div-1 from clock 0)."""
        out = []
        k = c0 // self.div
        while True:
            c = (k + 1) * self.div - 1
            if c > c1:
                return out
            if c >= c0:
                out.append(c)
            k += 1

    def _tick(self, c):
        if self.ofifo:
            self.last = self.ofifo.pop(0)
        else:
            self.missed += 1
            if self.pushed:
                self.missed_playing += 1
        self.out.append((c, self.last))

    def _advance(self, upto):
        """Apply external events for clocks <= upto."""
        while self.events and self.events[0][0] <= upto:
            c, kind, v = self.events.pop(0)
            if kind == "byte":
                if len(self.fifo) < 64:
                    self.fifo.append(v)
                    self.fifo_clk.append(c)
            elif kind in ("abort", "clear", "power"):
                # power: serial control W, an abort that resets the controls as well
                self.fifo = []
                self.fifo_clk = []
                if kind == "clear":
                    self.clear = 1
                else:
                    self.abort = 1
                    self.power |= kind == "power"
            elif kind == "ready":
                self.ready = 1
            elif kind == "vol":
                self.volf = 1
                self.vol = v
            elif kind == "hold":
                self.hold = v

    def step(self):
        w = self.iw[self.pc]
        op = OPS[w >> 37]
        d = (w >> 30) & 127
        a = self.mem[(w >> 23) & 127]
        b = self.mem[(w >> 16) & 127]
        imm = w & 0xFFFF
        last = self.clk + CLK_PER_INSTR - 1
        # Registers change at the end of a clock: a tick or byte "at clock c"
        # is seen by reads in later clocks. This instruction reads at its last
        # clock, so it sees what happened up to last - 1.
        for c in self._ticks(self.clk, last - 1):
            self._tick(c)
        self._advance(last - 1)
        npc = self.pc + 1
        res = None
        if op == "add": res = a + b
        elif op == "sub": res = a - b
        elif op == "and": res = a & b
        elif op == "or": res = a | b
        elif op == "xor": res = a ^ b
        elif op == "addi": res = a + sx(imm, 16)
        elif op == "andi": res = a & imm
        elif op == "ori": res = a | imm
        elif op == "lui": res = imm << 16
        elif op == "mul":
            p = sx(a, 27) * sx(b, 27)
            res = p >> SHIFTS[imm & 3]
        elif op == "muli":
            bf = (w >> 16) & 127
            k = sx(imm, 16) if bf & 4 else imm
            res = (sx(a, 27) * k) >> SHIFTS[bf & 3]
        elif op == "hi12": res = (a >> 20) & 0xFFF
        elif op == "sin": res = self.rom[(a >> 22) & 0x1FF]
        elif op in ("ldr", "ldrs"):
            ad = (a + sx(imm, 16)) & 0x7FFF
            v = self.rom[ad] if ad < ROM_WORDS else 0
            res = v if op == "ldr" else sx(v, 20)
        elif op == "ldm": res = self.mem[(a + sx(imm, 16)) & (MEM_WORDS - 1)]
        elif op == "stm":
            addr = (a + sx(imm, 16)) & (MEM_WORDS - 1)
            if addr:
                self.mem[addr] = b
        elif op in ("beq", "bne", "blt", "bge", "bltu"):
            sa, sb = s32(a), s32(b)
            take = {"beq": a == b, "bne": a != b, "blt": sa < sb, "bge": sa >= sb,
                    "bltu": a < b}[op]
            if take:
                npc = imm
        elif op == "jal":
            res = self.pc + 1
            npc = imm
        elif op == "jr":
            npc = a & PC_MASK
        elif op == "in":
            if imm == 0:
                res = ((1 if len(self.ofifo) <= OUT_DEPTH - 2 else 0) | (self.power << 1) | (self.abort << 2) |
                       (self.ready << 3) | (self.hold << 4) | (self.clear << 5) | (self.volf << 6))
                self.abort = self.ready = self.clear = self.power = self.volf = 0
            elif imm == 1:
                res = self.fifo.pop(0) if self.fifo else 0
                if self.fifo_clk:
                    self.fifo_clk.pop(0)
            elif imm == 2:
                self.rng = _xs(self.rng)
                res = (self.rng >> 16) - 32768
            elif imm == 3:
                res = len(self.fifo)
            elif imm == 4:
                # registered a clock ahead: a byte that arrived on the clock before is not seen yet
                n = sum(1 for c in self.fifo_clk if c <= last - 2)
                res = self.fifo[self.peek] if self.peek < n else -1
            elif imm == 5:
                res = self.vol
            elif imm == 6:
                self.rng2 = _xs(self.rng2)
                res = (self.rng2 >> 16) - 32768
            else:
                res = 0
        elif op == "out":
            # a tick on this clock reads the FIFO as it was before the write
            for c in self._ticks(last, last):
                self._tick(c)
            if imm == 0:
                v = max(-32768, min(32767, s32(a) >> 1))
                self.pushed.append(v)
                if len(self.ofifo) < OUT_DEPTH:
                    self.ofifo.append(v)
                else:
                    self.dropped += 1
            elif imm == 1:
                self.peek = a & 63
        if res is not None and d:
            self.mem[d] = res & M32
        # events on the last clock land after this instruction's reads and
        # clears (a set on the same edge as a clear wins)
        if op != "out":
            for c in self._ticks(last, last):
                self._tick(c)
        self._advance(last)
        self.pc = npc & PC_MASK
        self.clk += CLK_PER_INSTR
        self.icount += 1

    def run_until(self, clk):
        while self.clk < clk:
            self.step()
