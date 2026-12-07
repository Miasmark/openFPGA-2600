"""The AtariVox engine's program (docs/ATARIVOX.md, "The port"): the
planner and the synthesizer the engine runs, written once in the small
part of Python that voxc.py compiles to the engine's instructions. Run as
Python (voxc.py's Python mode, sjeng.py) it is the engine's specification;
compiled, it is the program; the two are checked sample for sample in the
emulator (sjhw.py).

The rules of that part of Python (voxc.py enforces them):
- integers only; mul(a, b, sh) is the engine's multiply (27-bit operands,
  sh 0, 7, 12 or 16), shr(x, n) and shl(x, n) shift by constants (through
  the multiply: x must fit 27 bits), wrap(x) keeps 32 bits;
- state is g.NAME or g.NAME[i] (data memory, or registers where PINNED
  says), the data ROM is rom[i] (roms[i] sign-extends its 20 bits);
- for loops over constant ranges are unrolled; while, if, break, continue
  and return as usual; no recursion.

Two threads share the engine. The planner (main) reads codes and turns each
sound into a record: its segments, frames and parameters in one of two
buffers. The synthesizer (svc, run at every tick of 16,052 Hz from the
planner's tick() calls) plays the records: every other tick a chip sample,
every tick the AtariVox's low pass on the held sample.

MIT licence, as the rest of the Pocket port's own code.
"""
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sjport as P                                          # noqa: E402
import vox_rom2 as V                                        # noqa: E402

ROM, SYM = V.build()

# ------------------------------------------------------------------ constants (evaluated by Python)
K_VOWEL, K_GLIDE, K_NASAL, K_VFRIC, K_FRIC, K_STOP, K_VSTOP, K_AFFR = range(8)
FX_VOICED, FX_DECAY, FX_EXPDECAY, FX_NSWEEP, FX_PULSED, FX_FADE = 1, 4, 16, 32, 64, 128
FX_ALL, FX_WANDER, FX_SHAPE, FX_SINE, FX_TRI = 256, 512, 3072, 1024, 2048
FX_ONE, FX_SMOOTH = 4096, 16384
FX_VP = FX_VOICED | FX_PULSED
F_EXT, F_VOICED = 0x10000, 0x20000
RAMF = 0x8000                       # a frame reference into the record's frames (else a ROM address)
END = 0x100                         # the end of a ROM code sequence
TK = int(round(8.026 * 65536))      # ms Q12 x TK >> 16 = ticks Q12
FAST_Q, SLOW_Q, SLOWV_Q = 43691, 87381, 84541
AHEAD = 120                         # plan the next sound when the current one has this many samples left

R_SIN, R_ENV, R_RECIP, R_RTAB, R_RECIP1P = SYM['SIN'], SYM['ENV'], SYM['RECIP'], SYM['R_TAB'], SYM['RECIP1P']
R_SQRT, R_VPERIOD, R_VOL = SYM['SQRT'], SYM['VPERIOD'], SYM['VOL']
R_SF_SPEECH, R_SF_FX, R_SF_STEP, R_SF_LOW = SYM['SF_SPEECH'], SYM['SF_FX'], SYM['SF_STEP'], SYM['SF_LOW']
R_ERB, R_DB40, R_BEND, R_PITCHF, R_ALLOJ = SYM['ERB'], SYM['DB40'], SYM['BEND'], SYM['PITCHF'], SYM['ALLOJ']
R_ALLO, R_ALLOG, R_PLAN_INDEX, R_COPY_INDEX = SYM['ALLO'], SYM['ALLOG'], SYM['PLAN_INDEX'], SYM['COPY_INDEX']
R_PERX, R_SWF, R_SWL, R_READY, R_PAUSE = SYM['PERX'], SYM['SWF'], SYM['SWL'], SYM['READY'], SYM['PAUSE']
AW = V.A_WORDS
A_KIND, A_MS, A_F1, A_F2, A_F3 = (V.A[k] for k in ('kind', 'ms', 'f1', 'f2', 'f3'))
A_A1, A_A2, A_A3, A_NF, A_NW, A_NA = (V.A[k] for k in ('a1', 'a2', 'a3', 'nf', 'nw', 'na'))
A_LV, A_OB, A_CL, A_RL, A_BA, A_BL = (V.A[k] for k in ('lv', 'ob', 'cl', 'rl', 'ba', 'bl'))
NPARAM = len(V.PARAM_KEYS)
(P_ATTACK, P_RELEASE, P_ONSET, P_ONSET_FROM, P_ONSET_GAIN, P_RELEASE_GAIN, P_ATTACK_FROM, P_PON, P_WFLOOR,
 P_THUMP, P_THK, P_NHK, P_NDK, P_BSCALE, P_LPA, P_LPR, P_LPC, P_LPS, P_LPCR, P_LPSR, P_LPT, P_FXBURST, P_FXBK,
 P_FXBMS, P_FXHPK, P_APLAIN, P_VAFTER) = range(NPARAM)

# the synthesizer's constants (sjfx.py)
RATE = P.RATE
K_INC = int(round((1 << 32) * (1 << 16) / (8000.0 * 4096)))
K_INC12 = int(round(K_INC / 4096.0))                        # the increment / 4096
K_NF = int(round((1 << 32) / RATE))
K_TONE = int(round(0.6 * 16 / 128 * 65536))
K_NOISE = int(round(0.86 / 128 * 65536))
K_GATE = int(round(0.02 * 65536))
K_PON = int(round(0.25 * 4096))
K_NSWEEP_HP = int(round(P.NSWEEP_HPK * 65536))
THUMP_TICKS = P.ticks(P.THUMP_MS)
RA_TICKS = P.ticks(30)              # the reference reads the command after a sound in its last 30 ms (READ_AHEAD_MS)
RECIP_THUMP = int(round(65536 / THUMP_TICKS))
K_WANDER_IN = int(round(P.WANDER_DEPTH / (0.57735 * math.sqrt(P.WANDER_RATE / 2.0)) * 65536))
K_WANDER_RATE = int(round(P.WANDER_RATE * 65536))
K_AM_IN = int(round(P.AM_DEPTH / (0.57735 * math.sqrt(P.AM_RATE / 2.0)) * 65536))
K_AM_RATE = int(round(P.AM_RATE * 65536))
K_AM_STEADY = int(round(P.AM_STEADY / P.AM_DEPTH * 65536))
K_LR = int(round(0.5 * math.log(10) / 20.0 * 65536 * 16))     # lr (Q8) x K_LR >> 12: Q16 of its natural log
K_DECAY = int(round(-P.DECAY_DB / 20.0 * math.log(10) * 65536))
K_GOFF = 45220                                              # 0.69, Q16
K_LPRK = int(round(math.exp(-1.0 / (P.LP_RISE * RATE / 1000.0)) * 65536))
K_HP40 = int(round(math.exp(-2.0 * math.pi * P.FX_OUT_HP / RATE) * 65536))
K_DIST2 = int(round(P.FX_DIST2 * 65536))
K_BEDHOLD = int(round(0.993770 * 65536))
K_BED48 = int(round(0.048 * 65536))
K_FXBED48, K_FXBED24 = int(round(2 * 0.048 * 65536)), int(round(2 * 0.024 * 65536))
K_FXBEDPOLE = int(round(P.FX_BED_POLE * 65536))
K_BEDPOLE = int(round(P.BED_POLE * 65536))
K_FXSLEW2 = int(round(2 * P.FX_SLEW * 65536))
K_SLEW2 = int(round(2 * P.SLEW * 65536))
_w = 2.0 * math.pi * P.LPF_FC / RATE
_h = 0.5 / min(P.LPF_Q, 0.499)
_rr = math.sqrt(_h * _h - 1.0)
_l0, _l1 = _w * (_h - _rr), _w * (_h + _rr)
K_E0, K_E1 = int(round(math.exp(-_l0 / 2) * 65536)), int(round(math.exp(-_l1 / 2) * 65536))
K_L4 = int(round(_l1 / (_l1 - _l0) * 65536))
K_L5 = int(round(_l1 / (2.0 * math.pi * P.LPF_ZERO / RATE) * 65536))
K_E01 = K_E0 - K_E1

# ------------------------------------------------------------------ the record buffers
H_NSEG, H_EFFECT, H_PITCH, H_VOL, H_BEND, H_RESET, H_PAUSE, H_TOTAL, H_SPEED, H_RA, H_RAV = range(11)
H_PARAMS = 11
H_SEGS = H_PARAMS + NPARAM
SEG_WORDS, MAX_SEGS = 5, 14         # ticks, flags word, from, to, extras address
S_TICKS, S_FW, S_FROM, S_TO, S_X = range(5)
H_FRAMES = H_SEGS + SEG_WORDS * MAX_SEGS
FRAME_WORDS, MAX_FRAMES = 10, 8
BUF_WORDS = H_FRAMES + FRAME_WORDS * MAX_FRAMES
FR_F, FR_A, FR_LV, FR_NF, FR_NW, FR_NA = 0, 3, 6, 7, 8, 9

# ------------------------------------------------------------------ state: data memory, some pinned to registers
STATE = dict(
    # the planner
    speed=1, pitch=1, bend=1, volume=1, fast=1, slow=1, slow_next=1, joined=1, after_pause=1, had_sound=1,
    last_voiced=1, prev_code=1, last_ok=1, last=FRAME_WORDS, repeat=1, romptr=1, psave=1, nfr=1, pb=1,
    abort_req=1, ready_req=1, power_req=1, hold=1, nb=1, pbend=1, ramp_seg=1, fhold=3, after_reset=1, after_snd=1,
    ra_at=1,
    # the hand-over: the next record's buffer is ready; samples left in the one playing
    p_ready=1, s_left=1, starved=1,
    # the synthesizer
    playing=1, effect=1, s_pitch=1, nseg=1, cur=1, stotal=1, vol_q=1, bend_q2=1, seg_fw=1, gate=1, voiced=1,
    att_r=1, rel_r=1, fxb_r=1, fxb_ticks=1, og=1, rg=1, slew_k=1,
    Fa=5, dF=5, Aa=5, dA=5, La=1, dL=1, NAa=1, dNA=1, nfa=1, dnf=1, nwa=1, dnw=1, r=1,
    xdk=1, xdif=5, lrk=1, lrg=1, decay_k=1, decay_g=1, ndk_k=1, nd_g=1, fade_d=1, fade_g=1, gcnt=1, goff=1,
    gate_r=1, pa=1, dpa=1, swi=1,
    c2rc=1, cr2=1, cg=1, nz0=1, nz1=1, nz2a=1, nz2b=1, hp=4,
    ptick=1, period=1, prec=1, vstarted=1, vcount=1, xvi=1, xai=5, fslon=1, fsv=1, fsli=5, ftgi=5, fsn=5, fsai=5,
    wander=1, am=1, thlp=1, fxblp=1, lprise=1, lpc=1, lps=1,
    bedhold=1, bed=1, vprev=1, hpz=1, held=1, held_v=1, z0=1, z1=1, tog=1, vox=1, vbed=1, vstage=1, onset_end=1,
    sf=20, buf=2 * BUF_WORDS,
)
# registers: the synthesizer's per-sample values and state
STATE.update(ph=5, F=5, A=5, tick=1, stick=1, n=1, fl=1, cb=1, sb=1, t=1, lv=1, NA=1)
PINNED = ('ph', 'F', 'A', 'tick', 'stick', 'cb', 'lv', 'NA', 'Fa', 'dF', 'Aa', 'dA', 'stotal', 'playing', 'nseg',
          'effect', 'xvi', 'ptick', 'period', 'bedhold', 'bed', 'vprev', 'hpz', 'z0', 'z1', 'wander', 'am', 's_left')


# ================================================================== the planner
def tk(ms):
    """Ticks for ms (Q12), rounded."""
    return shr(mul(ms, TK, 16) + 2048, 12)


def rnd_mul(x, f):
    """round(x f), f Q16."""
    return shr(mul(2 * x, f, 16) + 1, 1)


def divu(a, b):
    """floor(a / b), a >= 0, b > 0: restoring division, a under 2^26."""
    q = 0
    rem = 0
    bit = 25
    while bit >= 0:
        rem = rem + rem
        if a >= (1 << 25):
            rem = rem + 1
        a = a - (1 << 25) if a >= (1 << 25) else a
        a = a + a
        q = q + q
        if rem >= b:
            rem = rem - b
            q = q + 1
        bit = bit - 1
    return q


def rdiv(a, b):
    """round(a / b), a >= 0, b > 0."""
    return divu(a + a + b, b + b)


def af(i, k):
    return rom[R_ALLO + AW * i + k]


def afs(i, k):
    return roms[R_ALLO + AW * i + k]


def kind_of(code):
    if code >= 128 and code <= 199:
        return af(code - 128, A_KIND)
    return -1


def erb(f):
    """ERB of f (1/4 Hz), Q12: the table on 16 Hz steps, interpolated."""
    f = max(0, min(f, 4095 * 4))
    i = shr(f, 6)
    fr = f & 63
    e0 = rom[R_ERB + i]
    return e0 + shr(mul(rom[R_ERB + i + 1] - e0, fr, 0), 6)


def fw(ref, k):
    """Word k of a frame as the planner sees it (a ROM speech frame's F1-F3 bent)."""
    if ref >= RAMF:
        return g.buf[g.pb + H_FRAMES + ref - RAMF + k]
    v = rom[ref + k]
    if k < 3 and v > 0:
        v = v + g.pbend
    return v


def new_frame():
    """A frame in the record being planned; returns its reference."""
    i = g.nfr
    g.nfr = i + 1
    return RAMF + FRAME_WORDS * i


def fset(ref, k, v):
    g.buf[g.pb + H_FRAMES + ref - RAMF + k] = v


def fcopy(src):
    """A copy of a frame (ROM or the record's) as a frame in the record."""
    ref = new_frame()
    k = 0
    while k < FRAME_WORDS:
        fset(ref, k, fw(src, k))
        k = k + 1
    return ref


def silent_frame():
    ref = new_frame()
    k = 0
    while k < FRAME_WORDS:
        fset(ref, k, 0)
        k = k + 1
    fset(ref, FR_LV, 65536)
    return ref


def last_frame():
    """The voice's place at the end of the last sound, as a frame in the record."""
    ref = new_frame()
    k = 0
    while k < FRAME_WORDS:
        fset(ref, k, g.last[k])
        k = k + 1
    return ref


def last_voice():
    """The last sound ended with the voice sounding (a1 + a2 + a3 > 0)."""
    return g.last_ok and g.last[FR_A] + g.last[FR_A + 1] + g.last[FR_A + 2] > 0


def allo_frame(i, second):
    """The reference's allo_frame from the table, bent, as a frame in the record (a glide's: its first or second
    allophone's)."""
    if af(i, A_KIND) == K_GLIDE:
        i = af(i, A_F2) if second else af(i, A_F1)
        second = 0
    ref = new_frame()
    gb = R_ALLOG + 3 * i
    use_g = second and rom[gb] != 0
    for k in range(3):
        x = rom[gb + k] if use_g else af(i, A_F1 + k)
        fset(ref, FR_F + k, x * 64 + g.pbend if x > 0 else 0)
        fset(ref, FR_A + k, af(i, A_A1 + k) * 64)
    fset(ref, FR_LV, rom[R_DB40 + 64 + afs(i, A_LV)])
    fset(ref, FR_NF, af(i, A_NF) * 16)
    fset(ref, FR_NW, af(i, A_NW) * 16)
    fset(ref, FR_NA, af(i, A_NA) * 64)
    return ref


def seg_addr(j):
    return g.pb + H_SEGS + SEG_WORDS * j


def frame_room(n):
    """n more frames fit the record."""
    return g.nfr + n <= MAX_FRAMES


def lerp_frame(a, b, tq):
    """A frame tq (Q12) of the way from a to b, in the record."""
    ref = new_frame()
    k = 0
    while k < FRAME_WORDS:
        x = fw(a, k)
        fset(ref, k, x + mul(fw(b, k) - x, tq, 12))
        k = k + 1
    return ref


def split_at(at):
    """Split the record's segments at tick `at` from its start (the reference's split_at); returns the segment that
    starts there, or -1 (past the end, or no room)."""
    n = g.buf[g.pb + H_NSEG]
    acc = 0
    k = 0
    while k < n and acc + seg_ticks(k) <= at:
        acc = acc + seg_ticks(k)
        k = k + 1
    if k >= n:
        return -1
    if acc == at:
        return k
    if n >= MAX_SEGS or not frame_room(1):
        return -1
    s = seg_addr(k)
    nt = g.buf[s + S_TICKS]
    t1 = at - acc
    mid = lerp_frame(g.buf[s + S_FROM], g.buf[s + S_TO], rdiv(t1 * 4096, nt))
    j = n
    while j > k:
        a = seg_addr(j)
        w = 0
        while w < SEG_WORDS:
            g.buf[a + w] = g.buf[a - SEG_WORDS + w]
            w = w + 1
        j = j - 1
    g.buf[s + S_TICKS] = t1
    g.buf[s + S_TO] = mid
    g.buf[s + SEG_WORDS + S_TICKS] = nt - t1
    g.buf[s + SEG_WORDS + S_FROM] = mid
    g.buf[g.pb + H_NSEG] = n + 1
    return k + 1


def anticipate(at, f2, f3):
    """The sound's last `at` ticks bend F2 and F3 on one line to (f2, f3) (the reference's anticipate)."""
    total = total_ticks()
    if at <= 0 or at >= total - 1:
        return
    k = split_at(total - at)
    n = g.buf[g.pb + H_NSEG]
    if k < 0 or not frame_room(n - k):
        return
    s = seg_addr(k)
    f2a = fw(g.buf[s + S_FROM], FR_F + 1)
    f3a = fw(g.buf[s + S_FROM], FR_F + 2)
    el = 0
    prev = g.buf[s + S_FROM]
    while k < n:
        s = seg_addr(k)
        g.buf[s + S_FROM] = prev
        el = el + g.buf[s + S_TICKS]
        tq = rdiv(el * 4096, at)
        nx = fcopy(g.buf[s + S_TO])
        fset(nx, FR_F + 1, f2a + mul(f2 - f2a, tq, 12))
        fset(nx, FR_F + 2, f3a + mul(f3 - f3a, tq, 12))
        g.buf[s + S_TO] = nx
        prev = nx
        k = k + 1


def add_seg(nt, fa, fb, v):
    """A built segment (a stop's): no flags, no extras."""
    if nt > 0:
        s = seg_addr(g.buf[g.pb + H_NSEG])
        g.buf[s + S_TICKS] = nt
        g.buf[s + S_FW] = F_VOICED if v else 0
        g.buf[s + S_FROM] = fa
        g.buf[s + S_TO] = fb
        g.buf[s + S_X] = 0
        g.buf[g.pb + H_NSEG] = g.buf[g.pb + H_NSEG] + 1


def read_plan(addr):
    """A plan from the ROM into the record: its segments and its parameters."""
    n = rom[addr]
    pblk = rom[addr + 1]
    k = addr + 2
    j = 0
    while j < n:
        s = seg_addr(j)
        w = rom[k + 1]
        g.buf[s + S_TICKS] = rom[k]
        g.buf[s + S_FW] = w
        g.buf[s + S_FROM] = rom[k + 2]
        g.buf[s + S_TO] = rom[k + 3]
        k = k + 4
        g.buf[s + S_X] = 0
        if w & F_EXT:
            g.buf[s + S_X] = k
            k = k + 4
        j = j + 1
    g.buf[g.pb + H_NSEG] = n
    lo = rom[pblk]
    hi = rom[pblk + 1]
    k = pblk + 2
    i = 0
    m = lo
    while i < NPARAM:
        if i == 16:
            m = hi
        if m & 1:
            g.buf[g.pb + H_PARAMS + i] = roms[k]
            k = k + 1
        else:
            g.buf[g.pb + H_PARAMS + i] = 0
        m = shr(m, 1)
        i = i + 1


def first_frame(code):
    """The frame a sound starts on (its plan's first segment's end)."""
    return rom[rom[R_PLAN_INDEX + 4 * (code - 128)] + 5]


def sf(table):
    return rom[table + g.speed]


def sfs():
    """speed_factor(False) x Slow, Q16."""
    f = sf(R_SF_SPEECH)
    if g.slow:
        f = mul(f, SLOW_Q, 16)
    return f


def length_factor(kind):
    sp = g.speed
    if kind == K_VOWEL or kind == K_GLIDE or (kind == K_NASAL and sp > 118) or (kind == K_VFRIC and sp > 115):
        if sp > 115:
            f = sf(R_SF_STEP)
        elif sp < 114:
            f = sf(R_SF_LOW)
        else:
            f = sf(R_SF_FX)
    else:
        f = 65536 if sp > 114 else sf(R_SF_SPEECH)
    if kind == K_STOP or kind == K_AFFR or (kind == K_VSTOP and not g.slow):
        return f
    if kind == K_VSTOP:
        return mul(f, SLOW_Q, 16)
    if g.fast:
        f = mul(f, FAST_Q, 16)
    if g.slow:
        f = mul(f, SLOWV_Q if kind == K_VOWEL else SLOW_Q, 16)
    return f


def seg_ticks(j):
    return g.buf[seg_addr(j) + S_TICKS]


def set_ticks(j, v):
    g.buf[seg_addr(j) + S_TICKS] = v


def total_ticks():
    s = 0
    j = 0
    n = g.buf[g.pb + H_NSEG]
    while j < n:
        s = s + seg_ticks(j)
        j = j + 1
    return s


def prepare(code, nxt, copy):
    """The sound's record: its plan for the controls and the sounds around it (sjeng.py's prepare)."""
    pb = g.pb
    effect = 1 if code >= 200 else 0
    idx = code - 128
    kind = kind_of(code)
    ctx = 0
    g.nfr = 0
    g.buf[pb + H_EFFECT] = effect
    g.buf[pb + H_PITCH] = g.pitch
    g.buf[pb + H_VOL] = g.volume
    g.buf[pb + H_BEND] = g.pbend
    g.buf[pb + H_PAUSE] = 0
    g.buf[pb + H_SPEED] = g.speed
    g.buf[pb + H_RA] = 0
    base = R_PLAN_INDEX + 4 * idx
    if copy:
        addr = rom[R_COPY_INDEX + idx]
    else:
        addr = rom[base]
        if not effect and kind != K_VOWEL and kind != K_GLIDE and (idx < 17 or idx > 20):
            c = 0
            if g.after_pause and not (kind == K_VFRIC and g.after_reset):
                c = 1
            elif g.joined and g.last_ok:
                c = 2 if g.last_voiced else 3
            if c and rom[base + c]:
                addr = rom[base + c]
                ctx = c
    read_plan(addr)
    nseg = g.buf[pb + H_NSEG]
    lf = sf(R_SF_FX) if effect else length_factor(kind)
    t0 = total_ticks()
    t1 = max(1, rnd_mul(t0, lf))
    if not effect and (kind == K_VOWEL or kind == K_GLIDE) and g.pitch > 88:
        t1 = rnd_mul(t1, rom[R_PITCHF + g.pitch])
    p0 = seg_ticks(0)
    if not effect and not copy and ctx == 0 and nseg >= 2 and t1 != t0:
        if kind == K_GLIDE and nseg == 4:
            hold = rdiv(t1 * (p0 + seg_ticks(1)), t0)
            move = rdiv(t1 * seg_ticks(2), t0)
            a0 = min(p0, hold - 1)
            set_ticks(0, max(1, a0))
            set_ticks(1, max(1, hold - a0))
            set_ticks(2, max(1, move))
            set_ticks(3, max(1, t1 - hold - move))
        elif kind != K_VOWEL and nseg == 2:
            a0 = min(p0, t1 - 1)
            set_ticks(0, max(1, a0))
            set_ticks(1, max(1, t1 - a0))
        else:
            j = 0
            while j < nseg:
                set_ticks(j, max(1, rdiv(seg_ticks(j) * t1, t0)))
                j = j + 1
    else:
        j = 0
        while j < nseg:
            set_ticks(j, max(1, rnd_mul(seg_ticks(j), lf)))
            j = j + 1
    if not effect and not copy and (kind == K_STOP or kind == K_VSTOP):
        build_stop(code, nxt)
        ctx = 9
    if code == 190 and not copy and nxt >= 128 and last_voice():
        set_ticks(0, seg_ticks(0) + tk(mul(25 * 4096, sf(R_SF_SPEECH), 16)))
    if g.joined and not effect:
        g.buf[pb + H_PARAMS + P_ATTACK] = 0
        g.buf[pb + H_PARAMS + P_PON] = 0
        if last_voice() and g.buf[pb + H_NSEG] > 0 and ctx == 0:
            s0 = seg_addr(0)
            f0 = fcopy(g.buf[s0 + S_FROM])
            pk = kind_of(g.prev_code)
            own = pk == K_VSTOP and g.prev_code != 178 and g.prev_code != 179 and (kind == K_VOWEL or kind == K_GLIDE)
            for k in range(3):
                fset(f0, FR_F + k, g.last[FR_F + k])
                if not own:
                    fset(f0, FR_A + k, g.last[FR_A + k])
            if not own:
                fset(f0, FR_LV, g.last[FR_LV])
            g.buf[s0 + S_FROM] = f0
    if not last_voice() and not effect and not copy and (kind == K_VOWEL or kind == K_GLIDE or kind == K_NASAL or kind == K_VFRIC) and g.buf[pb + H_NSEG] > 0 and frame_room(1):
        s0 = seg_addr(0)
        fa = g.buf[s0 + S_FROM]
        if fw(fa, FR_A) + fw(fa, FR_A + 1) + fw(fa, FR_A + 2) + fw(fa, FR_NA) == 0 and g.fhold[0] + g.fhold[1] + g.fhold[2] > 0:
            f0 = fcopy(fa)
            for k in range(3):
                if g.fhold[k] > 0:
                    fset(f0, FR_F + k, g.fhold[k])
            g.buf[s0 + S_FROM] = f0
    nseg = g.buf[pb + H_NSEG]
    if kind == K_VOWEL and not copy and nseg == 2 and not effect:
        s0 = seg_addr(0)
        fa = g.buf[s0 + S_FROM]
        fb = g.buf[s0 + S_TO]
        # 5 ms per ERB of F1 / F2 from where the voice starts: the last sound, or the formants held over a hiss
        de = max(abs(erb(fw(fa, 0)) - erb(fw(fb, 0))), abs(erb(fw(fa, 1)) - erb(fw(fb, 1))))
        ms = max(5 * de, 25 * 4096)
        tr = tk(mul(ms, sfs(), 16))
        tot = seg_ticks(0) + seg_ticks(1)
        # after GE or NGE the vowel is longer by 8 (NGE 6) ms per ERB of F2 from the stop's release (AUD 9)
        if g.prev_code == 178 or g.prev_code == 143:
            d2 = abs(erb(fw(fa, 1)) - erb(fw(fb, 1)))
            tot = tot + tk(mul((6 if g.prev_code == 143 else 8) * d2, sf(R_SF_FX), 16))
        tr = min(tr, tot - 1)
        set_ticks(0, tr)
        set_ticks(1, tot - tr)
        # after KE it starts on the velar locus (F1 300, F2 2100 Hz) and glides from it to its own, 8 ms per ERB of
        # F2, and is 4 ms per ERB longer (AUD 10)
        if g.prev_code == 194 and frame_room(1):
            lf = fcopy(fb)
            fset(lf, FR_F, 1200 + g.pbend)
            fset(lf, FR_F + 1, 8400 + g.pbend)
            d2 = abs(erb(fw(lf, 1)) - erb(fw(fb, 1)))
            tot = tot + tk(mul(4 * d2, sf(R_SF_FX), 16))
            gl = min(tk(mul(8 * d2, sf(R_SF_FX), 16)), tot - tr - 1)
            set_ticks(1, tot - tr)
            if gl > 0:
                g.buf[s0 + S_TO] = lf
                s1 = seg_addr(1)
                g.buf[s1 + S_TICKS] = gl
                g.buf[s1 + S_FROM] = lf
                add_seg(tot - tr - gl, fb, fb, 1)
    if not effect:
        pk = kind_of(g.prev_code)
        g.buf[pb + H_PARAMS + P_VAFTER] = 1 if not g.after_pause and (pk == K_VSTOP or (g.prev_code >= 140 and g.prev_code <= 144)) else 0
        nk = kind_of(nxt) if nxt <= 199 else -1
        if idx == 8 and (nk == K_FRIC or nk == K_STOP or nk == K_AFFR or nxt == 145):
            g.buf[pb + H_PARAMS + P_ATTACK] = tk(20 * 4096)
            g.buf[pb + H_PARAMS + P_PON] = 0
    g.joined = 0
    if nxt >= 0 and not effect and nseg > 0:
        joins(code, nxt, kind, idx)
    # where the voice will be at the end: the last segment's end frame
    sl = seg_addr(g.buf[pb + H_NSEG] - 1)
    if g.buf[pb + H_NSEG] > 0:
        ref = g.buf[sl + S_TO]
        w = 0
        while w < FRAME_WORDS:
            g.last[w] = fw(ref, w)
            w = w + 1
        g.last_ok = 1
        g.last_voiced = 1 if g.buf[sl + S_FW] & F_VOICED else 0
    else:
        g.last_ok = 0
        g.last_voiced = 0
    if effect:
        g.last_ok = 0
    else:
        if code == 187 or code == 191:
            g.fhold[0] = 1600
            g.fhold[1] = 6400
        j = 0
        while j < g.buf[pb + H_NSEG]:
            ref = g.buf[seg_addr(j) + S_TO]
            if fw(ref, FR_A) + fw(ref, FR_A + 1) + fw(ref, FR_A + 2) > 0:
                for k in range(3):
                    g.fhold[k] = fw(ref, FR_F + k)
            j = j + 1
    g.buf[pb + H_RESET] = 0 if g.joined else 1
    g.buf[pb + H_TOTAL] = total_ticks()


def joins(code, nxt, kc, idx):
    """Followed at once by another sound: no release, and the next one's start covers this one's end."""
    pb = g.pb
    nseg = g.buf[pb + H_NSEG]
    sl = seg_addr(nseg - 1)
    nk = kind_of(nxt) if nxt <= 199 else -1
    lastv = g.buf[sl + S_FW] & F_VOICED
    nasal = code >= 140 and code <= 144
    # a voiced sound into SE bends F2 and F3 to ZZ's over its last 40 ms (AUD 27)
    if nxt == 187 and lastv:
        anticipate(tk(mul(40 * 4096, sf(R_SF_SPEECH), 16)), af(39, A_F1 + 1) * 64 + g.pbend, af(39, A_F1 + 2) * 64 + g.pbend)
    # GO into OW, OWRR, OWIY, OWWW releases on F2 1430 and F3 1920 Hz, F3 the stronger (AUD 32)
    if code == 179 and (nxt == 137 or nxt == 153 or nxt == 156 or nxt == 164) and frame_room(2):
        go_release()
    nseg = g.buf[pb + H_NSEG]
    sl = seg_addr(nseg - 1)
    # a vowel or glide into TT moves F2 to 1600 Hz over its last 20 ms (AUD 28)
    if nxt == 191 and (kc == K_VOWEL or kc == K_GLIDE) and total_ticks() > tk(20 * 4096) + 2:
        if split_at(total_ticks() - tk(20 * 4096)) > 0 and frame_room(1):
            nseg = g.buf[pb + H_NSEG]
            sl = seg_addr(nseg - 1)
            to = fcopy(g.buf[sl + S_TO])
            fset(to, FR_F + 1, 6400)
            g.buf[sl + S_TO] = to
    # NE or NO into GO or GE runs on 18 ms, 25 more before a Slow, none before a Fast (AUD 12)
    if (code == 141 or code == 142) and (nxt == 178 or nxt == 179) and not g.slow and not find_ahead(7):
        set_ticks(nseg - 1, seg_ticks(nseg - 1) + tk((43 if g.slow_next else 18) * 4096))
    # a sound but a stop or nasal before a slowed TT runs on 40 ms, unless a pause follows the TT (AUD 14)
    if nxt == 191 and g.slow_next and kc != K_STOP and not nasal:
        j = find_ahead(-1)
        c = peek(j + 1) if j >= 0 else -1
        if not (c >= 0 and c <= 6):
            set_ticks(nseg - 1, seg_ticks(nseg - 1) + tk(40 * 4096))
    # a slowed TT, not after a nasal, into a voiced sound releases 15 ms longer
    if code == 191 and g.slow and not (g.prev_code >= 140 and g.prev_code <= 144) and nxt <= 199 and nk != K_STOP and nk != K_FRIC:
        set_ticks(nseg - 1, seg_ticks(nseg - 1) + tk(15 * 4096))
    both = lastv and kc != K_STOP and kc != K_VSTOP and nxt <= 199 and nk != K_FRIC and nk != K_STOP
    cut = 0
    if nxt != code and kc != K_STOP:
        cut = tk(30 * 4096) if both else tk(15 * 4096)
    if nxt == 191 and not nasal and not g.slow_next:
        cut = 0
    # NE or NO into KE or KO: no overlap (AUD 13)
    if (code == 141 or code == 142) and (nxt == 194 or nxt == 195):
        cut = 0
    # PO after a vowel, into a voiced sound, overlaps 20 ms
    if code == 199 and g.last_ok and g.last[FR_A] > 0 and not (g.prev_code >= 140 and g.prev_code <= 144) and nxt <= 199 and nk != K_STOP and nk != K_FRIC:
        cut = tk(20 * 4096)
    # no overlap into TH (AUD 16)
    if nxt == 190:
        cut = 0
    if both and nxt <= 199:
        if code >= 140 and code <= 144 and nk == K_VOWEL:
            cut = tk(mul((22 if code == 140 else 13) * 4096, sfs(), 16))
        elif nxt >= 140 and nxt <= 144 and kc == K_VOWEL:
            cut = tk(mul(15 * 4096, sfs(), 16))
    crossing = 0
    vg_c = kc == K_VOWEL or kc == K_GLIDE or idx == 19 or idx == 20
    ni = nxt - 128
    vg_n = nk == K_VOWEL or nk == K_GLIDE or ni == 19 or ni == 20
    if both and nxt != code and vg_c and nxt <= 199 and vg_n:
        a = g.buf[sl + S_TO]
        b = first_frame(nxt)
        d = mul(abs(erb(fw(a, 0)) - erb(fw(b, 0))), 39322, 16) + abs(erb(fw(a, 1)) - erb(fw(b, 1)))
        term = roms[R_ALLOJ + idx]
        if idx != 19 and idx != 20:
            term = term + roms[R_ALLOJ + ni]
        ms = 64 * 4096 - mul(d, 30720, 12) + term * 4096
        ms = mul(ms, sf(R_SF_SPEECH), 16)
        if ms >= 0:
            cut = tk(ms)
            crossing = 1
        else:
            cut = 0
            set_ticks(nseg - 1, seg_ticks(nseg - 1) + tk(-ms))
    if kc == K_VSTOP and code != 178 and code != 179 and nxt != code and (nk == K_VOWEL or nk == K_GLIDE):
        d = abs(erb(fw(g.buf[sl + S_TO], 1)) - erb(fw(first_frame(nxt), 1)))
        extra = mul(30 * 4096 - 10 * d, sf(R_SF_SPEECH), 16)
        if extra > 0:
            cut = cut + tk(extra)
        elif code != 171:
            set_ticks(nseg - 1, seg_ticks(nseg - 1) + tk(-extra))
    if cut > 0 and seg_ticks(nseg - 1) > cut + 1:
        set_ticks(nseg - 1, seg_ticks(nseg - 1) - cut)
    elif crossing and cut > 0 and nseg > 1 and total_ticks() > cut + tk(20 * 4096):
        left = cut
        while left > 0 and g.buf[pb + H_NSEG] > 0:
            j = g.buf[pb + H_NSEG] - 1
            if seg_ticks(j) > left:
                set_ticks(j, seg_ticks(j) - left)
                left = 0
            else:
                left = left - seg_ticks(j)
                g.buf[pb + H_NSEG] = j
    g.buf[pb + H_PARAMS + P_RELEASE] = 0
    g.joined = 1


def go_release():
    """GO's release (and its nasal ramp) on F2 1430 and F3 1920 Hz, A2 halved, A3 six times A3's end level."""
    n = g.buf[g.pb + H_NSEG]
    s = seg_addr(n - 1)
    to = g.buf[s + S_TO]
    a2 = mul(fw(to, FR_A + 1), 32768, 16)
    a3 = fw(to, FR_A + 2) * 6
    m = 2
    q = s
    if g.ramp_seg >= 0 and g.ramp_seg < n - 1 and frame_room(4):
        m = 4
        q = seg_addr(g.ramp_seg)
    k = 0
    while k < m:
        a = (s if k < 2 else q) + (S_FROM if k == 0 or k == 2 else S_TO)
        x = fcopy(g.buf[a])
        fset(x, FR_F + 1, 5720 + g.pbend)
        fset(x, FR_F + 2, 7680 + g.pbend)
        fset(x, FR_A + 1, a2)
        fset(x, FR_A + 2, a3)
        g.buf[a] = x
        k = k + 1


def build_stop(code, nxt):
    """A stop as the reference's add_stop builds it (sjeng.py's build_stop)."""
    pb = g.pb
    i = code - 128
    kind = af(i, A_KIND)
    g.buf[pb + H_NSEG] = 0
    g.nfr = 0
    g.ramp_seg = -1
    silent = silent_frame()
    if g.joined and last_voice():
        frm = last_frame()
    else:
        frm = silent_frame()
    voiced_from = fw(frm, FR_A) + fw(frm, FR_A + 1) + fw(frm, FR_A + 2) + fw(frm, FR_NA) > 0
    tgt = allo_frame(i, 0)
    t2 = allo_frame(i, 1)
    ms = af(i, A_MS) * 5 * 4096
    if kind == K_VSTOP and g.slow:
        ms = mul(ms, SLOW_Q, 16)
    rel = tk(ms if g.speed > 114 else mul(ms, sf(R_SF_SPEECH), 16))
    gone = silent
    if kind == K_VSTOP:
        gone = new_frame()
        for k in range(3):
            fset(gone, FR_F + k, fw(tgt, FR_F + k))
        fset(gone, FR_A, fw(tgt, FR_A))
        fset(gone, FR_A + 1, mul(fw(tgt, FR_A + 1), 7864, 16))
        fset(gone, FR_A + 2, mul(fw(tgt, FR_A + 2), 7864, 16))
        fset(gone, FR_LV, mul(fw(tgt, FR_LV), rom[R_DB40 + 64 + afs(i, A_BL)], 16))
        fset(gone, FR_NF, 0)
        fset(gone, FR_NW, 0)
        fset(gone, FR_NA, 0)
        if i >= 46 and i <= 49:
            fset(gone, FR_A + 1, mul(fw(tgt, FR_A + 1), 3277, 16))
            fset(gone, FR_A + 2, mul(fw(tgt, FR_A + 2), 3277, 16))
            fset(gone, FR_NF, 1000)
            fset(gone, FR_NW, 800)
            fset(gone, FR_NA, 4 * 64)
        if i == 42 or i == 43:
            fset(gone, FR_A + 1, 0)
            fset(gone, FR_A + 2, 0)
            fset(gone, FR_NF, 1800)
            fset(gone, FR_NW, 1400)
            fset(gone, FR_NA, 6 * 64)
    bar = gone if kind == K_VSTOP and not voiced_from else frm
    clms = af(i, A_CL)
    if clms == 0:
        clms = 30
    if kind == K_VSTOP and not voiced_from and nxt >= 0 and not g.slow_next and not g.slow and clms > 30:
        clms = 30
    if voiced_from and clms < 45:
        clms = 45
    if kind == K_VSTOP and voiced_from and i == 47:
        clms = clms + 13
    if kind == K_STOP and g.after_pause:
        clms = clms + 15
    last_nasal = g.prev_code >= 140 and g.prev_code <= 144
    if (i == 66 or i == 67) and last_nasal and voiced_from:
        clms = clms + 15
    if kind == K_STOP and g.slow and voiced_from and (nxt < 0 or i != 63):
        clms = clms + 20
    nasal_join = kind == K_VSTOP and last_nasal and voiced_from
    clq = clms * 4096
    if nasal_join:
        clms = 38
        if (i == 46 or i == 47 or i == 50 or i == 51) and not g.slow:
            clms = clms + 10
        if g.prev_code == 143:
            clms = clms + 40
        clq = mul(clms * 4096, SLOW_Q, 16) if g.slow else clms * 4096
    closure = tk(mul(clq, sf(R_SF_SPEECH), 16))
    t10 = tk(10 * 4096)
    if i == 43 and not voiced_from:
        ev = fcopy(gone)
        fset(ev, FR_A, mul(fw(gone, FR_A), 9830, 16))
        add_seg(tk(9 * 4096), ev, ev, 1)
        add_seg(tk(2 * 4096), silent, silent, 0)
    bar_a = fw(bar, FR_A) + fw(bar, FR_A + 1) + fw(bar, FR_A + 2)
    if nasal_join:
        quiet = fcopy(gone)
        fset(quiet, FR_LV, mul(fw(gone, FR_LV), 10387, 16))
        fset(quiet, FR_A, mul(fw(quiet, FR_A), 19661, 16))
        fset(quiet, FR_A + 1, mul(fw(quiet, FR_A + 1), 163840, 16))
        fset(quiet, FR_A + 2, mul(fw(quiet, FR_A + 2), 163840, 16))
        fset(quiet, FR_F + 1, mul(fw(bar, FR_F + 1), 60293, 16))
        fset(quiet, FR_F + 2, mul(fw(bar, FR_F + 2), 53740, 16))
        fade = mul(closure, 42684, 16)
        add_seg(fade, bar, quiet, 1)
        add_seg(closure - fade, quiet, quiet, 1)
    elif kind == K_STOP and bar_a + fw(bar, FR_NA) > 0 and closure > t10 + 1:
        add_seg(t10, bar, gone, bar_a > 0)
        add_seg(closure - t10, gone, gone, 0)
    else:
        add_seg(closure, bar, gone, kind == K_VSTOP or bar_a > 0)
    nasal_ramp = 0
    if nasal_join and rel > t10 + 1:
        low = fcopy(tgt)
        fset(low, FR_LV, mul(fw(tgt, FR_LV), 20724, 16))
        g.ramp_seg = g.buf[pb + H_NSEG]
        add_seg(t10, low, tgt, 1)
        add_seg(rel - t10, tgt, t2, 1)
        nasal_ramp = 1
    else:
        add_seg(rel, tgt, t2, kind == K_VSTOP)
    pp = pb + H_PARAMS
    g.buf[pp + P_ONSET] = 0 if nasal_ramp else tk(af(i, A_OB) * 4096)
    n = g.buf[pb + H_NSEG]
    s = 0
    j = 0
    while j < n - 1:
        s = s + seg_ticks(j)
        j = j + 1
    g.buf[pp + P_ONSET_FROM] = s
    rl = afs(i, A_RL)
    g.buf[pp + P_RELEASE_GAIN] = shr(rom[R_DB40 + 64 + rl], 4) if rl != 0 and s > 0 else 4096
    if kind == K_VSTOP and not voiced_from:
        g.buf[pp + P_ATTACK] = tk(3 * 4096)
    if g.buf[pp + P_ONSET] > 0:
        g.buf[pp + P_ATTACK] = 0
    if kind == K_VSTOP and af(i, A_BA) and not voiced_from:
        g.buf[pp + P_ATTACK] = tk(af(i, A_BA) * 4096)


# ------------------------------------------------------------------ the code stream
def avail():
    """Bytes ready to read: the ROM sequence's, else the FIFO's."""
    if g.romptr:
        return 1
    return inp(3)


def peek(j):
    """Byte j ahead (0 the next), or -1 if it hasn't arrived."""
    p = g.romptr
    if p:
        while j > 0 and rom[p] != END:
            p = p + 1
            j = j - 1
        if rom[p] != END:
            return rom[p]
    out(1, j)
    return inp(4)


def getbyte():
    while True:
        if g.abort_req:
            restart()
        if g.ready_req:
            g.ready_req = 0
            g.psave = g.pitch
            g.romptr = R_READY
        p = g.romptr
        if p:
            c = rom[p]
            if c != END:
                g.romptr = p + 1
                return c
            g.romptr = 0
            g.pitch = g.psave
        elif inp(3):
            return inp(1)
        else:
            idle()


def idle():
    tick()


def skip_len(c):
    """What the reference's look-ahead steps over between sounds: Fast, Slow, Stress, Relax, Wait (1 byte), Volume,
    Speed, Pitch, Bend, Repeat (2); 0 for anything else, which ends the phrase (a pause, Delay, Reset, the ports...)."""
    if c == 7 or c == 8 or (c >= 14 and c <= 16):
        return 1
    if (c >= 20 and c <= 23) or c == 26:
        return 2
    return 0


def next_sound():
    """The next sound code ahead, or -1 (the phrase ends before it, or nothing yet)."""
    j = 0
    while True:
        c = peek(j)
        if c >= 128 and c <= 254:
            return c
        n = skip_len(c) if c >= 0 else 0
        if n == 0:
            return -1
        j = j + n


def find_ahead(want):
    """Among the codes before the next sound: 1 if `want` (Fast 7, Slow 8) is there, else 0; with want -1, the next
    sound's place (-1 if the phrase ends first)."""
    j = 0
    while True:
        c = peek(j)
        if c >= 128 and c <= 254:
            return j if want < 0 else 0
        if c == want:
            return 1
        n = skip_len(c) if c >= 0 else 0
        if n == 0:
            return -1 if want < 0 else 0
        j = j + n


def take_buffer():
    """Wait until the other buffer is free and the sound playing is near its end. An abort or a clear meanwhile
    drops the sound read (the reference keeps only the command playing)."""
    while g.p_ready or (g.playing and g.s_left > AHEAD):
        wait()
    if g.abort_req:
        restart()
    g.pb = BUF_WORDS * g.nb


def hand_over():
    g.p_ready = 1
    g.nb = 1 - g.nb


def pause(ticks):
    if ticks >= tk(70 * 4096):
        for k in range(3):
            g.fhold[k] = 0
    g.joined = 0
    g.after_pause = g.had_sound
    g.last_ok = 0
    take_buffer()
    pb = g.pb
    g.buf[pb + H_NSEG] = 0
    g.buf[pb + H_PAUSE] = ticks
    g.buf[pb + H_TOTAL] = ticks
    g.buf[pb + H_RESET] = 1
    hand_over()


def sound(c):
    copies = 1
    if c <= 199:
        copies = max(g.repeat, 1)
    g.repeat = 0
    k = 0
    while k < copies:
        again = k > 0 or (g.joined and g.prev_code == c and c <= 199)
        take_buffer()
        # what follows, read as late as the reference reads it (as the sound before ends): bytes sent one a frame
        # have arrived by then
        later = c if k < copies - 1 else next_sound()
        g.slow_next = find_ahead(8)
        g.pbend = 4 * roms[R_BEND + g.bend]
        prepare(c, later, again)
        hand_over()
        k = k + 1
    g.prev_code = c
    g.after_snd = 1
    g.after_pause = 0
    g.after_reset = 0
    g.had_sound = 1
    g.fast = 0
    g.slow = 0


def reset_controls():
    """The defaults (Reset, 31; power on): the controls, the one-shot modifiers, the last sound and the held
    formants (the reference's reset_controls)."""
    g.volume = 96
    g.speed = 114
    g.pitch = 88
    g.bend = 5
    g.repeat = 0
    g.fast = 0
    g.slow = 0
    g.prev_code = -1
    g.after_reset = 1
    for k in range(3):
        g.fhold[k] = 0


def main():
    """The planner: codes in, records out."""
    reset_controls()
    g.prev_code = -1
    g.romptr = 0
    while True:
        main_loop()


def main_loop():
    """Restarted here after an abort or a clear; a power on (serial control W) resets the controls too."""
    if g.power_req:
        g.power_req = 0
        reset_controls()
        g.prev_code = -1
    g.abort_req = 0
    g.romptr = 0
    g.repeat = 0
    g.fast = 0
    g.slow = 0
    g.joined = 0
    g.last_ok = 0
    g.after_pause = 0
    g.had_sound = 0
    while True:
        c = getbyte()
        ra = g.after_snd
        g.after_snd = 0
        if (c >= 20 and c <= 26) or (c >= 28 and c <= 30):
            x = getbyte()
            if ra and (c == 20 or c == 21):
                # read ahead: the sound just planned changes its level or rate in its last 30 ms (the reference's
                # read_ahead)
                b = BUF_WORDS * (1 - g.nb)
                g.buf[b + H_RAV] = min(x, 127)
                g.buf[b + H_RA] = c
            if c == 20:
                g.volume = min(x, 127)
            elif c == 21:
                g.speed = min(x, 127)
            elif c == 22:
                g.pitch = x
            elif c == 23:
                g.bend = min(x, 15)
            elif c == 26:
                g.repeat = x
            elif c == 30:
                pause(tk(10 * 4096 * x))
        elif c <= 6:
            f = rom[R_SF_STEP + g.speed] if g.speed > 115 else rom[R_SF_FX + g.speed]
            pause(tk(mul(rom[R_PAUSE + c] * 4096, f, 16)))
        elif c == 7:
            g.fast = 1
        elif c == 8:
            g.slow = 1
        elif c == 31:
            reset_controls()
        elif c >= 128 and c <= 254:
            sound(c)


# ================================================================== the synthesizer
def svc(st):
    """The planner's poll found st (in 0) not zero: the flags, and while the output FIFO has room a chip sample,
    through the low pass twice (the FIFO is read at every tick, 16,052 Hz)."""
    if st & 110:
        svc_flags(st)
    g.hold = st & 16
    if st & 1:
        x = chip_sample()
        for k in range(2):
            y = lowpass(x)
            out(0, y)


def svc_flags(st):
    """Serial control: an abort (W, also a power on) stops the voice, a clear (R) drops the sound planned next and
    lets the one playing play on (both restart the planner), a volume written (N) takes effect at once; "Ready"."""
    if st & 2:
        g.power_req = 1
    if st & 4:
        g.abort_req = 1
        g.playing = 0
        g.p_ready = 0
        g.s_left = 0
    if st & 32:
        g.abort_req = 1
        if g.p_ready:
            g.p_ready = 0
            g.nb = 1 - g.nb
    if st & 64:
        v = inp(5)
        g.volume = v
        g.vol_q = rom[R_VOL + v]
        if g.p_ready:
            g.buf[BUF_WORDS * (1 - g.nb) + H_VOL] = v
    if st & 8:
        g.ready_req = 1


def lowpass(x):
    """The AtariVox's low pass, one engine tick on the held chip sample (Q16): its two poles, then the zero. The
    output port makes it the 16-bit sample (Q16 / 2, saturated)."""
    if x == 0 and g.z0 > -64 and g.z0 < 64 and g.z1 > -64 and g.z1 < 64:
        g.z0 = 0
        g.z1 = 0
    u1 = g.z0 - x
    g.z0 = x + mul(u1, K_E0, 16)
    g.z1 = x + mul(g.z1 - x, K_E1, 16) + mul(mul(u1, K_L4, 16), K_E01, 16)
    return g.z1 + mul(K_L5, g.z0 - g.z1, 16)


def noise():
    return inp(2)


def noise2():
    return inp(6)


def silence_sample():
    """The output's high pass rings down; within 64 (of 65,536) it is 0, as flooring would leave it short of 0."""
    h = mul(g.hpz, K_HP40, 16)
    if h > -64 and h < 64:
        h = 0
    g.hpz = h
    return -h


def reset_voice():
    """sjfx.py's silence: the voice and the noise band start afresh."""
    g.ptick = 0
    g.vstarted = 0
    g.vcount = 0
    g.nz0 = 0
    g.nz1 = 0
    g.nz2a = 0
    g.nz2b = 0
    for k in range(4):
        g.hp[k] = 0


def chip_sample():
    """One chip sample (Q16): the record playing, the next one, a pause or silence."""
    if g.playing and g.stick >= g.stotal:
        if g.buf[g.cb + H_RESET]:
            reset_voice()
        g.playing = 0
    if not g.playing:
        if not g.p_ready or g.hold:
            g.s_left = 0
            if g.stotal:
                g.starved = g.starved + 1
                g.stotal = 0
            return silence_sample()
        start_record()
    if g.stick == g.ra_at:
        read_ahead()
    g.s_left = g.stotal - g.stick
    if g.nseg == 0:
        g.stick = g.stick + 1
        return silence_sample()
    return synth_tick()


def read_ahead():
    """The command after the sound, read in its last 30 ms: Volume at once; Speed rescales what is left of it (the
    segment playing from the next tick; its glide's t jumps as the reference's does, its decays keep their rate)."""
    cb = g.cb
    c = g.buf[cb + H_RA]
    v = g.buf[cb + H_RAV]
    if c == 20:
        g.vol_q = rom[R_VOL + v]
    elif c == 21:
        a = 147 if g.effect else 162
        sc = divu((a - v) * 65536, a - g.buf[cb + H_SPEED])
        tot = 0
        k = 0
        while k < g.nseg:
            s = cb + H_SEGS + SEG_WORDS * k
            n = g.buf[s + S_TICKS]
            if k == g.cur:
                n = g.tick + 1 + rnd_mul(n - g.tick - 1, sc)
                g.n = n
                g.r = divu(67108863, max(n - 1, 1))
            elif k > g.cur:
                n = max(1, rnd_mul(n, sc))
            g.buf[s + S_TICKS] = n
            tot = tot + n
            k = k + 1
        g.stotal = tot


def start_record():
    """The pending record starts playing."""
    cb = BUF_WORDS * (1 - g.nb)
    g.cb = cb
    g.ra_at = -1
    g.p_ready = 0
    g.playing = 1
    g.nseg = g.buf[cb + H_NSEG]
    g.stotal = g.buf[cb + H_TOTAL]
    g.cur = 0
    g.tick = 0
    g.stick = 0
    if g.nseg == 0:
        reset_voice()
        return
    g.effect = g.buf[cb + H_EFFECT]
    g.s_pitch = g.buf[cb + H_PITCH]
    g.vol_q = rom[R_VOL + g.buf[cb + H_VOL]]
    g.bend_q2 = g.buf[cb + H_BEND]
    pp = cb + H_PARAMS
    a = g.buf[pp + P_ATTACK]
    g.att_r = rom[R_RECIP + min(a, 1023)] if a else 0
    a = g.buf[pp + P_RELEASE]
    g.rel_r = rom[R_RECIP + min(a, 1023)] if a else 0
    g.thlp = 0
    g.fxblp = 0
    a = g.buf[pp + P_FXBMS]
    g.fxb_ticks = a
    g.fxb_r = rom[R_RECIP + min(a, 1023)]
    g.lpc = g.buf[pp + P_LPC]
    g.lps = g.buf[pp + P_LPS]
    g.lprise = 65536
    g.og = g.buf[pp + P_ONSET_GAIN]
    g.onset_end = g.buf[pp + P_ONSET_FROM] + g.buf[pp + P_ONSET]
    g.rg = g.buf[pp + P_RELEASE_GAIN]
    g.slew_k = mul(g.buf[pp + P_BSCALE], K_FXSLEW2 if g.effect else K_SLEW2, 16)
    # the read ahead: at the last segment's start for a fading effect, else RA_TICKS before the end
    g.ra_at = max(0, g.stotal - RA_TICKS)
    if g.buf[cb + H_SEGS + SEG_WORDS * (g.nseg - 1) + S_FW] & FX_FADE:
        g.ra_at = g.stotal - g.buf[cb + H_SEGS + SEG_WORDS * (g.nseg - 1) + S_TICKS]


def iexp_step(c, r):
    """exp(c / n) as a Q16 factor, c Q16, r the segment's reciprocal (2^26 / n): 1 + x + x^2/2 + x^3/6."""
    x = shr(mul(c, shr(r, 6), 16), 4)
    x2 = mul(x, x, 16)
    x3 = mul(x2, x, 16)
    return 65536 + x + mul(x2, 32768, 16) + mul(x3, 10923, 16)


def ffw(ref, k, effect):
    """Word k of a frame as the synthesizer sees it (ROM speech frames bent now)."""
    if ref >= RAMF:
        return g.buf[g.cb + H_FRAMES + ref - RAMF + k]
    v = rom[ref + k]
    if k < 3 and v > 0:
        v = v + g.bend_q2
    return v


def fhz(ref, k, effect):
    """Tone k's frequency (Q12 Hz) and level (Q12) in a frame; the effects' frames have five tones."""
    if k < 3:
        return ffw(ref, k, effect)
    if effect and ref < RAMF:
        v = rom[ref + 10 + k - 3]
        return v + g.bend_q2 if v > 0 else 0
    return 0


def fam(ref, k, effect):
    if k < 3:
        return ffw(ref, 3 + k, effect)
    if effect and ref < RAMF:
        return rom[ref + 12 + k - 3]
    return 0


def noise_coefs(nf, nw):
    """The noise band's resonance for centre nf and width nw (Hz), Q16 (sjfx.py)."""
    ph = wrap(mul(nf, K_NF, 0) + 0x40000000)
    c = sin32(ph) * 16
    r = rom[R_RTAB + min(shr(max(nw, 10), 4), 255)]
    r2 = mul(r, r, 16)
    t1 = mul(65536 - r2, rom[R_RECIP1P + min(shr(r2, 8), 255)], 16)
    t2 = mul(65536 + r2, 65536 + r2, 16) - mul(mul(r2, 4 * c, 16), c, 16)
    g2 = max(0, mul(t1, t2, 16))
    g.c2rc = mul(2 * r, c, 16)
    g.cr2 = r2
    g.cg = rom[R_SQRT + min(shr(g2, 8), 1023)]


def seg_start():
    """A segment starts: its frames' values and differences, its per-tick factors."""
    sb = g.cb + H_SEGS + SEG_WORDS * g.cur
    g.sb = sb
    n = g.buf[sb + S_TICKS]
    g.n = n
    w = g.buf[sb + S_FW]
    fl = w & 0xFFFF
    g.fl = fl
    g.voiced = 1 if w & F_VOICED else 0
    g.vox = 1 if g.voiced and g.s_pitch > 0 else 0
    g.vbed = 1 if (fl & FX_VOICED) and not (fl & (FX_ALL | FX_SMOOTH)) else 0
    g.vstage = 1 if g.voiced and not (fl & FX_VP) else 0
    fa = g.buf[sb + S_FROM]
    fb = g.buf[sb + S_TO]
    e = g.effect
    dn = max(n - 1, 1)
    r = divu(67108863, dn)
    g.r = r
    j = 0
    while j < 5:
        x = fhz(fa, j, e) * 1024
        g.sf[j] = x
        g.sf[5 + j] = fhz(fb, j, e) * 1024 - x
        x = fam(fa, j, e) * 64
        g.sf[10 + j] = x
        g.sf[15 + j] = fam(fb, j, e) * 64 - x
        j = j + 1
    for k in range(5):
        g.Fa[k] = g.sf[k]
        g.dF[k] = g.sf[5 + k]
        g.Aa[k] = g.sf[10 + k]
        g.dA[k] = g.sf[15 + k]
    x = shr(ffw(fa, FR_LV, e), 4)
    g.La = x
    g.dL = shr(ffw(fb, FR_LV, e), 4) - x
    x = ffw(fa, FR_NA, e) * 64
    g.NAa = x
    g.dNA = ffw(fb, FR_NA, e) * 64 - x
    x = ffw(fa, FR_NF, e)
    g.nfa = x
    g.dnf = ffw(fb, FR_NF, e) - x
    x = ffw(fa, FR_NW, e)
    g.nwa = x
    g.dnw = ffw(fb, FR_NW, e) - x
    if fl & FX_EXPDECAY:
        g.xdk = iexp_step(-4 * 65536, r)
        for k in range(5):
            g.xdif[k] = -g.dF[k]
    noise_coefs(g.nfa, g.nwa)
    xa = g.buf[sb + S_X]
    gate = 0
    lr = 0
    pa = 0
    pbq = 0
    if xa:
        gate = rom[xa]
        pa = roms[xa + 1]
        pbq = roms[xa + 2]
        lr = roms[xa + 3]
    g.gate = gate
    g.lrk = iexp_step(mul(lr, K_LR, 12), r) if lr else 0
    g.lrg = 65536
    g.decay_k = iexp_step(K_DECAY, r) if fl & FX_DECAY else 0
    g.decay_g = 65536
    g.ndk_k = 0
    nd = g.buf[g.cb + H_PARAMS + P_NDK]
    if nd and g.cur == g.nseg - 1 and n > 1:
        g.ndk_k = iexp_step(nd, r)
    g.nd_g = 65536
    g.fade_d = shr(r, 10) if fl & FX_FADE else 0
    g.fade_g = 65536
    g.gcnt = 0
    g.goff = mul(gate, K_GOFF, 16) if gate else 0
    g.gate_r = rom[R_RECIP + min(gate, 1023)]
    g.pa = pa
    g.dpa = pbq - pa
    g.swi = -1


def synth_tick():
    """One chip sample of the record playing (sjfx.py's tick_one, its glides by t)."""
    if g.tick == 0:
        seg_start()
    fl = g.fl
    n = g.n
    tick = g.tick
    if tick >= n - 1:
        t = 65536
    else:
        t = shr(mul(tick, g.r, 0), 10)
    g.t = t
    if fl & FX_EXPDECAY:
        for k in range(5):
            g.F[k] = g.Fa[k] + g.dF[k] + g.xdif[k]
            g.A[k] = g.Aa[k] + mul(g.dA[k], t, 16)
    else:
        for k in range(3):
            g.F[k] = g.Fa[k] + mul(g.dF[k], t, 16)
            g.A[k] = g.Aa[k] + mul(g.dA[k], t, 16)
        if g.effect:
            for k in range(3, 5):
                g.F[k] = g.Fa[k] + mul(g.dF[k], t, 16)
                g.A[k] = g.Aa[k] + mul(g.dA[k], t, 16)
        else:
            g.F[3] = 0
            g.F[4] = 0
            g.A[3] = 0
            g.A[4] = 0
    lv = g.La + mul(g.dL, t, 16)
    if g.lrk:
        lv = mul(lv, g.lrg, 16)
    g.lv = lv
    na = g.NAa + mul(g.dNA, t, 16)
    g.NA = na
    stick = g.stick
    # FX_SMOOTH: a tone switching on or off ramps over 24 ticks
    if fl & FX_SMOOTH:
        for k in range(5):
            if stick == 0:
                g.xai[k] = g.A[k]
            x = g.xai[k]
            ak = g.A[k]
            if ak < 2048 or x < 2048 or (2 * x < ak and x < 8192):
                g.xai[k] = x + mul(ak - x, 2731, 16)
            else:
                g.xai[k] = ak
            g.A[k] = g.xai[k]
    elif g.effect:
        for k in range(5):
            g.xai[k] = g.A[k]
    if g.effect:
        leaps(fl)
    else:
        g.fslon = 0
    v = 0
    voiced = g.vox
    want = 4096 if voiced else 0
    if not (fl & FX_SMOOTH) or stick == 0:
        g.xvi = want
    elif want > g.xvi:
        g.xvi = g.xvi + mul(want - g.xvi, 2731, 16)
    else:
        g.xvi = want
    venv = 4096
    if voiced:
        venv = voice(fl)
        v = g.held_v
    else:
        v = unvoiced(fl)
    if na > 0:
        nb = noise_band(fl, venv)
        v = v + nb
    v = shape(v, fl)
    g.stick = stick + 1
    v = output_stage(v, g.vstage)
    g.hpz = g.hpz + mul(65536 - K_HP40, v - g.hpz, 16)
    v = v - g.hpz
    # the step to the next tick
    g.tick = tick + 1
    if fl & FX_EXPDECAY:
        for k in range(5):
            g.xdif[k] = mul(g.xdif[k], g.xdk, 16)
    if g.lrk:
        g.lrg = mul(g.lrg, g.lrk, 16)
    if g.tick >= n:
        g.tick = 0
        g.cur = g.cur + 1
    return v


def leaps(fl):
    """The effects' leaps: a tone already sounding whose frequency leaps by more than 25 % plays the midpoint for
    12 ticks."""
    if not g.fslon:
        for k in range(5):
            g.fsli[k] = g.F[k]
            g.ftgi[k] = g.F[k]
            g.fsn[k] = 0
            g.fsai[k] = 0
        g.fslon = 1
    plain = 0
    if not (fl & FX_VP) and not g.fsv:
        plain = 1
    g.fsv = 1 if fl & FX_VP else 0
    for k in range(5):
        prev = g.fsai[k]
        g.fsai[k] = g.A[k]
        if g.A[k] > 0 and prev > 0:
            ft = g.ftgi[k]
            g.ftgi[k] = g.F[k]
            if plain and ft > 0 and g.F[k] > 0 and (4 * g.F[k] > 5 * ft or 4 * ft > 5 * g.F[k]):
                g.fsli[k] = mul(g.fsli[k] + g.F[k], 32768, 16)
                g.fsn[k] = 12
            else:
                m = g.fsn[k]
                if m > 0:
                    g.fsn[k] = m - 1
                else:
                    g.fsli[k] = g.F[k]
            g.F[k] = g.fsli[k]
        else:
            g.fsli[k] = g.F[k]
            g.ftgi[k] = g.F[k]
            g.fsn[k] = 0


def voice(fl):
    """The voiced part of a sample into g.held_v; returns the voice's envelope (Q12)."""
    if g.ptick <= 0:
        if fl & FX_VP:
            rq = max(g.s_pitch * 256 + g.pa + mul(g.dpa, g.t, 16), 2560)
            g.period = divu(2048000 + rq - 1, rq)
            if (rq & 255) == 0 and rom[R_PERX + min(shr(rq, 8), 255)]:
                g.period = g.period + 1
        else:
            g.period = rom[R_VPERIOD + max(g.s_pitch, 10)]
        g.ptick = g.period
        g.prec = rom[R_RECIP + min(g.period, 1023)]
        if not g.vstarted:
            g.vcount = 0
        pp = g.cb + H_PARAMS
        if not g.effect and g.buf[pp + P_APLAIN] and not g.buf[pp + P_VAFTER]:
            g.vcount = g.vcount + 1
            if g.vcount == 3:
                g.ptick = g.ptick + 12
        g.vstarted = 1
    nfm = 3
    if (fl & FX_VOICED) and not (fl & FX_ALL):
        nfm = 1 if fl & FX_ONE else 2
    if g.ptick == g.period and not (fl & FX_PULSED):
        for k in range(3):
            if k < nfm:
                g.ph[k] = 0
    age = g.period - g.ptick
    sh = fl & FX_SHAPE
    if sh:
        x = 4096
        if age < g.period:
            x = mul(age, g.prec, 7)
        x = min(x, 4096)
        if sh == FX_SINE:
            env = 2048 + mul(sin32(wrap(mul(x, 1048576, 0) + 0x40000000)), 2048, 12)
        elif sh == FX_TRI:
            env = x
        else:
            env = 4096 if x < 2048 else 0
    else:
        env = rom[R_ENV + age] if age < 64 else 0
    sm = 0
    for k in range(3):
        if k < nfm:
            sm = sm + mul(g.A[k], sin32(g.ph[k]), 12)
            g.ph[k] = wrap(g.ph[k] + mul(g.F[k], K_INC, 16))
    lv = g.lv
    tt = mul(mul(mul(sm, env, 12), lv, 12), g.xvi, 12)
    v = -mul(tt, 512, 12)
    extra = 0
    for k in range(5):
        if k >= nfm and not (k >= 3 and g.A[k] <= 0 and g.F[k] <= 0):
            extra = extra + mul(mul(g.A[k], sin32(g.ph[k]), 12), lv, 12)
            g.ph[k] = wrap(g.ph[k] + mul(g.F[k], K_INC, 16))
    if extra:
        v = v + mul(extra, K_TONE, 16)
    g.ptick = g.ptick - 1
    g.held_v = v
    return env


def unvoiced(fl):
    g.ptick = 0
    g.vstarted = 0
    g.vcount = 0
    g.wander = g.wander + mul(mul(noise2(), K_WANDER_IN, 16) - g.wander, K_WANDER_RATE, 16)
    g.am = g.am + mul(mul(noise2(), K_AM_IN, 16) - g.am, K_AM_RATE, 16)
    acc = 0
    lv = g.lv
    for k in range(5):
        if g.F[k] > 0 and g.A[k] > 0:
            acc = acc + mul(mul(g.A[k], sin32(g.ph[k]), 12), lv, 12)
    if fl & FX_WANDER:
        wd = g.wander
        for k in range(5):
            inc = mul(g.F[k], K_INC, 16)
            g.ph[k] = wrap(g.ph[k] + inc + mul(mul(mul(g.F[k], K_INC12, 16), wd, 16), 4096, 0))
    else:
        for k in range(5):
            g.ph[k] = wrap(g.ph[k] + mul(g.F[k], K_INC, 16))
    v = mul(acc, K_TONE, 16)
    if fl & FX_WANDER:
        v = v + mul(v, g.am, 16)
    else:
        v = v + mul(v, mul(g.am, K_AM_STEADY, 16), 16)
    return v


def noise_band(fl, venv):
    """The noise band: its resonance, the high pass, the thump; returns its part of the sample."""
    lvl = 65536
    pp = g.cb + H_PARAMS
    if (fl & FX_NSWEEP) and g.gate > 0:
        p = mul(g.gcnt, g.gate_r, 7)
        sw = min(2 * p if p < 2048 else 2 * (4096 - p), 4096)
        i = min(shr(sw, 7), 32)
        if i != g.swi:
            g.swi = i
            noise_coefs(mul(g.nfa, rom[R_SWF + i], 16), g.nwa)
        lvl = rom[R_SWL + i]
    elif (g.dnf or g.dnw) and (g.tick & 15) == 0 and g.tick > 0:
        noise_coefs(g.nfa + mul(g.dnf, g.t, 16), g.nwa + mul(g.dnw, g.t, 16))
    ex = noise()
    y = mul(g.cg, ex, 16) + mul(g.c2rc, g.nz0, 16) - mul(g.cr2, g.nz1, 16)
    g.nz1 = g.nz0
    g.nz0 = y
    if g.effect and (fl & FX_WANDER):
        y2 = mul(g.cg, y, 16) + mul(g.c2rc, g.nz2a, 16) - mul(g.cr2, g.nz2b, 16)
        g.nz2b = g.nz2a
        g.nz2a = y2
        y = y2
    if fl & FX_ALL:
        lvl = mul(lvl, venv, 12)
    yo = y
    hk = g.buf[pp + P_FXHPK]
    if not g.effect or (fl & FX_NSWEEP) or hk > 0:
        k = g.buf[pp + P_NHK]
        if g.effect:
            k = hk if hk > 0 else K_NSWEEP_HP
        o1 = mul(k, g.hp[1] + y - g.hp[0], 16)
        g.hp[0] = y
        g.hp[1] = o1
        o2 = mul(k, g.hp[3] + o1 - g.hp[2], 16)
        g.hp[2] = o1
        g.hp[3] = o2
        band = o2
        if g.ndk_k:
            band = mul(band, g.nd_g, 16)
            g.nd_g = mul(g.nd_g, g.ndk_k, 16)
        yo = band + mul(ex, g.buf[pp + P_WFLOOR], 16)
    th = g.buf[pp + P_THUMP]
    if th and g.stick < THUMP_TICKS:
        g.thlp = g.thlp + mul(g.buf[pp + P_THK], ex - g.thlp, 16)
        yo = yo + mul(mul(th, g.thlp, 16), 65536 - mul(g.stick, RECIP_THUMP, 0), 16)
    gg = mul(mul(g.lv, g.NA, 12), lvl, 16)
    return mul(mul(gg, K_NOISE, 16), yo, 12)


def shape(v, fl):
    """The gate, the decay and fade, the sound's attack, release and onset, an effect's burst, a stop's low pulse."""
    pp = g.cb + H_PARAMS
    gate = g.gate
    if gate > 0:
        if not (fl & FX_NSWEEP) and g.gcnt >= g.goff:
            v = mul(v, K_GATE, 16)
        g.gcnt = g.gcnt + 1 if g.gcnt + 1 < gate else 0
    if g.decay_k:
        v = mul(v, g.decay_g, 16)
        g.decay_g = mul(g.decay_g, g.decay_k, 16)
    if g.fade_d:
        v = mul(v, g.fade_g, 16)
        g.fade_g = max(0, g.fade_g - g.fade_d)
    st = g.stick
    att = g.buf[pp + P_ATTACK]
    if st < att:
        r = mul(st, g.att_r, 7)
        if g.buf[pp + P_PON]:
            r = K_PON + mul(4096 - K_PON, r, 12)
        v = mul(v, r, 12)
    af_ = g.buf[pp + P_ATTACK_FROM]
    if af_ > 0 and st >= af_ and st - af_ < att:
        v = mul(v, mul(st - af_, g.att_r, 7), 12)
    rel = g.buf[pp + P_RELEASE]
    if g.stotal - st < rel:
        v = mul(v, mul(g.stotal - st, g.rel_r, 7), 12)
    of = g.buf[pp + P_ONSET_FROM]
    if st >= of and st < g.onset_end:
        v = mul(v, g.og, 12)
    if of > 0 and st >= of:
        v = mul(v, g.rg, 12)
    fxb = g.buf[pp + P_FXBURST]
    if fxb and st < g.fxb_ticks:
        g.fxblp = g.fxblp + mul(g.buf[pp + P_FXBK], 2 * noise() - g.fxblp, 16)
        v = v + mul(mul(fxb, g.fxblp, 16), 65536 - mul(mul(st, g.fxb_r, 7), 16, 0), 16)
    lpa = g.buf[pp + P_LPA]
    if lpa and st >= g.buf[pp + P_LPT]:
        v = v + mul(mul(lpa, g.lps, 16), 65536 - g.lprise, 16)
        g.lprise = mul(g.lprise, K_LPRK, 16)
        lpcr = g.buf[pp + P_LPCR]
        lpsr = g.buf[pp + P_LPSR]
        lpr = g.buf[pp + P_LPR]
        c = mul(g.lpc, lpcr, 16) - mul(g.lps, lpsr, 16)
        g.lps = mul(mul(g.lps, lpcr, 16) + mul(g.lpc, lpsr, 16), lpr, 16)
        g.lpc = mul(c, lpr, 16)
    return v


def output_stage(v, voice_):
    v = mul(v, g.vol_q, 12)
    if g.effect:
        v = v + mul(mul(v, v, 16), K_DIST2, 16)
    r = noise()
    if voice_:
        av = abs(v)
        g.bedhold = av if av > g.bedhold else mul(g.bedhold, K_BEDHOLD, 16)
        v = v + mul(mul(r, g.bedhold, 16), K_BED48, 16)
    elif g.effect:
        g.bed = g.bed + mul(K_FXBEDPOLE, v - g.vprev - g.bed, 16)
        v = v + mul(mul(r, g.bed, 16), g.slew_k, 16)
        av = abs(v)
        g.bedhold = av if av > g.bedhold else mul(g.bedhold, K_BEDHOLD, 16)
        v = v + mul(mul(r, g.bedhold, 16), K_FXBED48 if g.vbed else K_FXBED24, 16)
    else:
        g.bed = g.bed + mul(K_BEDPOLE, v - g.vprev - g.bed, 16)
        v = v + mul(mul(r, g.bed, 16), g.slew_k, 16)
    g.vprev = v
    return v
