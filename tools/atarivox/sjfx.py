#!/usr/bin/env python3
"""The port's synthesizer in the engine's arithmetic (docs/ATARIVOX.md,
"The port"): sjport.py's tick() and output stage done in integers, with the
operations the engine has (voxeng.py: 32-bit adds, a 27 x 27 multiply
shifted by 0, 7, 12 or 16, the half-sine table, the LFSR, ROM tables) and
divisions only once a segment, a voice period or a sound. The engine's
program is to match this sample for sample; score_vs_ref.py measures what
the integers cost against sjport.py.

  sjfx.py OUT.wav CODES...

Number formats (Qn: n fraction bits):
  frequencies   Hz, Q12 (to 11.4 kHz: 26 bits), stepped per tick; the
                phase step is F * K_INC >> 16, 32-bit phases wrapping
  levels        the formants' a (0-41) and the sound's lv (0.0006-13.3), Q20
                while they glide (the noise's na, to 231, Q16), Q12 when
                multiplied
  noise         a 32-bit xorshift's top 16 bits less 32768 (uniform, Q16
                of +-0.5);
                the resonance's and high passes' coefficients Q16
  the output    Q16 (1.0 = 65536) until the AtariVox's low pass, which runs
                every engine tick (two per chip sample, 16,052 Hz) on the
                held chip sample
The planner is still sjport.py's (floats); its frames are quantised as the
ROM will hold them (f to 1/4 Hz, a and na to 1/64, lv Q12).

MIT licence, as the rest of the Pocket port's own code.
"""
import math
import os
import struct
import sys
import wave

import sjport as P

RATE = P.RATE
TICK_RATE = 2 * RATE                      # the engine's tick: two per chip sample
M32 = 0xFFFFFFFF


def sx(x, bits):
    x &= (1 << bits) - 1
    return x - (1 << bits) if x >> (bits - 1) else x


def s32(x):
    return sx(x, 32)


def mul(a, b, sh):
    """The engine's multiply: both operands as 27-bit signed, the product shifted right (arithmetic), the low
    32 bits kept."""
    assert sh in (0, 7, 12, 16)
    return s32((sx(a, 27) * sx(b, 27)) >> sh)


def chk(x, what):
    """A value that must stay inside the multiplier's 27 bits."""
    assert -(1 << 26) <= x < (1 << 26), (what, x)
    return x


def fdiv(a, b):
    """The engine's division (a routine, once a segment): floor(a / b), b > 0."""
    return a // b


# tables (the data ROM)
SIN = [int(round(4095 * math.sin(2 * math.pi * i / 1024))) for i in range(512)]


def sin32(ph):
    """The engine's sin: the half-period table at phase bits 30-22, negated when bit 31 is set. Q12."""
    v = SIN[(ph >> 22) & 0x1FF]
    return -v if ph & 0x80000000 else v


K_INC = int(round((1 << 32) * (1 << 16) / (8000.0 * 4096)))          # Q12 Hz -> phase step, >> 16
ENV = [0] + [int(round(4096 * max(0.0, 1.0 - (age - P.ENV_RISE) / P.ENV_FALL))) for age in range(1, 60)]  # Q12
RECIP = [0] + [int(round((1 << 24) / n)) for n in range(1, 1024)]                                   # 2^24 / n


def q(x, n):
    return int(round(x * (1 << n)))


def quant_frame(fr):
    """A frame as the ROM holds it: f in 1/4 Hz, a and na in 1/64, lv Q12, nf and nw in Hz."""
    return {'f': [round(x * 4) / 4 for x in fr['f']], 'a': [round(x * 64) / 64 for x in fr['a']],
            'lv': round(fr['lv'] * 4096) / 4096, 'nf': round(fr['nf']), 'nw': round(fr['nw']),
            'na': round(fr['na'] * 64) / 64}


class Fx(P.Port):
    def __init__(self, plans):
        super().__init__(plans)
        self.ph = [0] * P.NTONE
        self.rng = 0x2545F491
        self.nz0 = self.nz1 = 0                   # resonance, Q16
        self.nz2 = [0, 0]                         # its second stage (M0)
        self.xvi = 0
        self.hp = [0, 0, 0, 0]
        self.hpz = 0                              # 40 Hz high pass, Q16
        self.bedhold_i = 0
        self.bed_i = 0
        self.vprev_i = 0
        self.ticks_out = []                       # engine ticks' output, Q16
        self.z0 = self.z1 = 0
        self.held = 0
        k = math.exp(-2.0 * math.pi * P.FX_OUT_HP / RATE)
        self.K_HP40 = q(k, 16)
        # the AtariVox low pass, per engine tick (half a chip sample), held input: its two poles exactly
        w = 2.0 * math.pi * P.LPF_FC / RATE
        h = 0.5 / min(P.LPF_Q, 0.499)
        rr = math.sqrt(h * h - 1.0)
        l0, l1 = w * (h - rr), w * (h + rr)
        self.E0, self.E1 = q(math.exp(-l0 / 2), 16), q(math.exp(-l1 / 2), 16)
        self.L4 = q(l1 / (l1 - l0), 16)
        self.L5 = q(l1 / (2.0 * math.pi * P.LPF_ZERO / RATE), 16)
        self.vol_q = None

    # ------------------------------------------------------------ the noise source (in 2)
    def noise(self):
        """A 32-bit xorshift (13, 17, 5), stepped once a read; its top 16 bits less 32768. (The first engine's
        16-bit LFSR, read as a word, gives each sample as the last one shifted a bit: far from white.)"""
        x = self.rng
        x ^= (x << 13) & M32
        x ^= x >> 17
        x ^= (x << 5) & M32
        self.rng = x
        return (x >> 16) - 32768                  # Q16 of [-0.5, 0.5)

    # ------------------------------------------------------------ a segment starts
    def seg_start(self, s):
        fa, fb = quant_frame(s['from']), quant_frame(s['to'])
        n = s['ticks']
        dn = max(n - 1, 1)
        fl = s['flags']
        self.sF = [chk(q(fa['f'][k], 12), 'F') for k in range(P.NTONE)]
        tF = [chk(q(fb['f'][k], 12), 'F') for k in range(P.NTONE)]
        self.dF = [fdiv(tF[k] - self.sF[k], dn) if n > 1 else 0 for k in range(P.NTONE)]
        if fl & P.FX_EXPDECAY:
            # f = fb + (fa - fb) exp(-4 t): the difference decays by exp(-4 / (n - 1)) a tick
            self.xdk = q(math.exp(-4.0 / dn), 16)
            self.xtgt = tF
            self.xdif = [self.sF[k] - tF[k] for k in range(P.NTONE)]
        self.sA = [chk(q(fa['a'][k], 20), 'A') for k in range(P.NTONE)]
        tA = [q(fb['a'][k], 20) for k in range(P.NTONE)]
        self.dA = [fdiv(tA[k] - self.sA[k], dn) if n > 1 else 0 for k in range(P.NTONE)]
        self.sL = chk(q(fa['lv'], 20), 'L')
        self.dL = fdiv(q(fb['lv'], 20) - self.sL, dn) if n > 1 else 0
        self.sNA = chk(q(fa['na'], 16), 'NA')                               # Q16: na reaches 231
        self.dNA = fdiv(q(fb['na'], 16) - self.sNA, dn) if n > 1 else 0
        self.nfa, self.nfb, self.nwa, self.nwb = fa['nf'], fb['nf'], fa['nw'], fb['nw']
        self.noise_coefs(self.nfa, self.nwa)
        # the level ramp (lr, half-decibels across the part): a factor a tick
        self.lrk = q(math.exp(s['lr'] / dn * (0.5 * math.log(10) / 20.0)), 16) if s['lr'] else 0
        self.lrg = 65536
        self.decay_k = q(math.exp(-P.DECAY_DB / dn / 20.0 * math.log(10)), 16) if fl & P.FX_DECAY else 0
        self.decay_g = 65536
        self.ndk_k = 0
        if self.ndk > 0.0 and self.cur == len(self.seg) - 1 and n > 1:
            self.ndk_k = q(math.exp(math.log(self.ndk) / dn), 16)
        self.nd_g = 65536
        self.fade_d = fdiv(65536, dn) if fl & P.FX_FADE else 0
        self.fade_g = 65536

    def noise_coefs(self, nf, nw):
        """The resonance's coefficients for centre nf and width nw (ROM tables in the engine: exp, cos, sqrt)."""
        r = math.exp(-math.pi * max(nw, 10.0) / RATE)
        c = math.sin(2 * math.pi * (nf / RATE + 0.25))
        r2 = r * r
        g = math.sqrt(max(0.0, (1.0 - r2) * ((1.0 + r2) ** 2 - 4.0 * r2 * c * c) / (1.0 + r2)))
        self.c2rc, self.cr2, self.cg = q(2 * r * c, 16), q(r2, 16), q(g, 16)

    # ------------------------------------------------------------ one chip sample
    def play(self, segs, prm, effect, code=0):
        self._seg_started = -1
        self.att_r = self.rel_r = 0
        super().play(segs, prm, effect, code)

    def tick_one(self):
        s = self.seg[self.cur]
        if self._seg_started != self.cur:
            self._seg_started = self.cur
            if self.tick == 0:
                self.seg_start(s)
            if self.cur == 0:
                self.att_r = RECIP[min(self.attack, 1023)] if self.attack else 0
                self.rel_r = RECIP[min(self.release, 1023)] if self.release else 0
        fl = s['flags']
        n = s['ticks']
        # the frame this tick
        F = list(self.sF)
        if fl & P.FX_EXPDECAY:
            F = [self.xtgt[k] + self.xdif[k] for k in range(P.NTONE)]
        A = [mul(a, 16, 12) for a in self.sA]                               # Q20 -> Q12 (>> 8)
        Af = [a / 4096.0 / 64.0 * 64.0 for a in A]                          # for the smoothing rules, as floats of a
        lv = mul(self.sL, 16, 12)                                           # Q12
        if self.lrk:
            lv = mul(lv, self.lrg, 16)
        NA = mul(self.sNA, 256, 12)                                         # Q16 -> Q12 of na (>> 4)
        # FX_SMOOTH and the effects' leaps: on the a and f values (floats here; the engine's own logic later)
        fa = [x / 4096.0 for x in A]
        ff = [x / 4096.0 for x in F]
        if fl & P.FX_SMOOTH:
            if self.stick == 0:
                self.xa = list(fa)
            for k in range(P.NTONE):
                onoff = fa[k] < 0.5 or self.xa[k] < 0.5 or (self.xa[k] < fa[k] * 0.5 and self.xa[k] < 2.0)
                self.xa[k] = self.xa[k] + (fa[k] - self.xa[k]) / 24.0 if onoff else fa[k]
                fa[k] = self.xa[k]
        else:
            self.xa = list(fa)
        if self.effect:
            if not self.fslon:
                self.fsl = list(ff)
                self.ftg = list(ff)
                self.fsn = [0] * P.NTONE
                self.fslon = 1
            vz = 1 if fl & (P.FX_VOICED | P.FX_PULSED) else 0
            plain = not vz and not self.fsv
            self.fsv = vz
            for k in range(P.NTONE):
                tg = ff[k]
                was = self.fsa[k] > 0.0
                self.fsa[k] = fa[k]
                if fa[k] <= 0.0 or not was:
                    self.fsl[k] = self.ftg[k] = tg
                    self.fsn[k] = 0
                    continue
                if plain and self.ftg[k] > 0.0 and tg > 0.0 and (tg > 1.25 * self.ftg[k] or self.ftg[k] > 1.25 * tg):
                    self.fsl[k] = 0.5 * (self.fsl[k] + tg)
                    self.fsn[k] = 12
                elif self.fsn[k] > 0:
                    self.fsn[k] -= 1
                else:
                    self.fsl[k] = tg
                self.ftg[k] = tg
                ff[k] = self.fsl[k]
        else:
            self.fslon = 0
        A = [int(round(x * 4096)) for x in fa]
        F = [int(round(x * 4096)) for x in ff]
        nf = self.nfa + (self.nfb - self.nfa) * self.tick // max(n - 1, 1)
        nw = self.nwa + (self.nwb - self.nwa) * self.tick // max(n - 1, 1)
        self.last = {'f': [x / 4096.0 for x in F], 'a': [x / 4096.0 for x in A], 'lv': lv / 4096.0,
                     'nf': nf, 'nw': nw, 'na': NA / 4096.0}

        v = 0                                                               # Q16
        voiced = s['voiced'] and self.pitch > 0
        want = 4096 if voiced else 0
        if not (fl & P.FX_SMOOTH) or self.stick == 0:
            self.xvi = want
        else:
            self.xvi = self.xvi + (want - self.xvi) // 24 if want > self.xvi else want
        if voiced:
            if self.ptick <= 0:
                rate = self.pitch + s['pa'] + ((s['pb'] - s['pa']) * self.tick / (n - 1) if n > 1 else s['pb'] - s['pa'])
                rate = max(rate, 10.0)
                step = int(rate * 65536.0 / 8000.0)
                if fl & (P.FX_VOICED | P.FX_PULSED):
                    self.period = int(math.ceil(8000.0 / rate))
                    if rate == int(rate) and int(rate) in (44, 51, 53, 56, 63, 77, 87, 88, 92, 104, 127, 151):
                        self.period += 1
                else:
                    self.period = 65536 // step + 1
                self.ptick = self.period
                self.prec = RECIP[min(self.period, 1023)]
                if not self.vstarted:
                    self.vcount = 0
                if not self.effect and self.aplain and not self.vafter:
                    self.vcount += 1
                    if self.vcount == 3:
                        self.ptick += 12
                self.vstarted = True
            nfm = 3 if (not (fl & P.FX_VOICED) or (fl & P.FX_ALL)) else (1 if fl & P.FX_ONE else 2)
            if self.ptick == self.period and not (fl & P.FX_PULSED):
                for k in range(nfm):
                    self.ph[k] = 0
            age = self.period - self.ptick
            sh = fl & P.FX_SHAPE
            if sh:
                x = mul(age, self.prec, 12)                                 # Q12 of age / period
                x = min(x, 4095) if age < self.period else 4096
                if sh == P.FX_SINE:
                    e = sin32((x * 1048576 + 0x40000000) & M32)              # cos: a quarter turn on
                    env = 2048 + mul(e, 2048, 12)
                elif sh == P.FX_TRI:
                    env = x
                else:
                    env = 4096 if x < 2048 else 0
            else:
                env = ENV[age] if age < len(ENV) else 0
            sm = 0                                                          # Q12 of sum a sin
            for k in range(nfm):
                sm += mul(A[k], sin32(self.ph[k]), 12)
                self.ph[k] = (self.ph[k] + mul(F[k], K_INC, 16)) & M32
            # v -= xv env sm / 128 lv  (Q16)
            t = mul(mul(sm, env, 12), lv, 12)                               # Q12 of sum * env * lv
            t = mul(t, self.xvi, 12)
            v -= mul(t, 512, 12)                                            # Q12 / 128 as Q16: x 16 / 128, >> 3
            v_extra = 0
            for k in range(nfm, P.NTONE):
                if k >= 3 and A[k] <= 0 and F[k] <= 0:
                    continue
                v_extra += mul(mul(A[k], sin32(self.ph[k]), 12), lv, 12)
                self.ph[k] = (self.ph[k] + mul(F[k], K_INC, 16)) & M32
            v += mul(v_extra, q(0.6 * 16 / 128, 16), 16) if v_extra else 0
            self.venv = env / 4096.0
            self.ptick -= 1
        else:
            self.ptick = 0
            self.vstarted = False
            self.vcount = 0
            self.venv = 1.0
            self.wander += (P.WANDER_DEPTH / (0.57735 * math.sqrt(P.WANDER_RATE / 2.0)) * self.rj() - self.wander) * P.WANDER_RATE
            self.am += (P.AM_DEPTH / (0.57735 * math.sqrt(P.AM_RATE / 2.0)) * self.rj() - self.am) * P.AM_RATE
            acc = 0
            for k in range(P.NTONE):
                if F[k] > 0 and A[k] > 0:
                    acc += mul(mul(A[k], sin32(self.ph[k]), 12), lv, 12)
                inc = mul(F[k], K_INC, 16)
                if fl & P.FX_WANDER:
                    inc = (inc + mul(inc, q(self.wander, 16), 16)) & M32
                self.ph[k] = (self.ph[k] + inc) & M32
            v += mul(acc, q(0.6 * 16 / 128, 16), 16)
            amf = self.am * (1.0 if fl & P.FX_WANDER else P.AM_STEADY / P.AM_DEPTH)
            v += mul(v, q(amf, 16), 16)

        if NA > 0:
            nfc, lvl = nf, 65536
            if (fl & P.FX_NSWEEP) and s['gate'] > 0:
                p = (self.tick % s['gate']) / s['gate']
                sw = p / 0.5 if p < 0.5 else 1.0 - (p - 0.5) / 0.5
                nfc = nf * (0.5 + 1.35 * sw)
                lvl = q(math.exp(-5.0 * sw / 20.0 * math.log(10)), 16)
                self.noise_coefs(nfc, nw)
            elif (nf, nw) != (self.nfa, self.nwa) and (self.tick & 15) == 0:
                self.noise_coefs(nf, nw)                                    # a moving band: every 16 ticks
            ex = self.noise()                                               # Q16
            y = mul(self.cg, ex, 16) + mul(self.c2rc, self.nz0, 16) - mul(self.cr2, self.nz1, 16)
            self.nz1, self.nz0 = self.nz0, chk(y, 'nz')
            if self.effect and (fl & P.FX_WANDER):
                y2 = mul(self.cg, y, 16) + mul(self.c2rc, self.nz2[0], 16) - mul(self.cr2, self.nz2[1], 16)
                self.nz2 = [y2, self.nz2[0]]
                y = y2
            if fl & P.FX_ALL:
                lvl = mul(lvl, int(self.venv * 4096), 12)
            yo = y
            if not self.effect or (fl & P.FX_NSWEEP) or self.fxhpk > 0.0:
                k = q((self.fxhpk if self.fxhpk > 0.0 else P.NSWEEP_HPK) if self.effect else self.nhk, 16)
                o1 = mul(k, self.hp[1] + y - self.hp[0], 16)
                self.hp[0], self.hp[1] = y, o1
                o2 = mul(k, self.hp[3] + o1 - self.hp[2], 16)
                self.hp[2], self.hp[3] = o1, o2
                band = o2
                if self.ndk_k:
                    band = mul(band, self.nd_g, 16)
                    self.nd_g = mul(self.nd_g, self.ndk_k, 16)
                yo = band + mul(ex, q(self.wfloor, 16), 16)
            if self.thump > 0.0 and self.stick < P.ticks(P.THUMP_MS):
                self.thlp += self.thk * (ex / 65536.0 - self.thlp)
                yo += int(65536 * self.thump * self.thlp * (1.0 - self.stick / P.ticks(P.THUMP_MS)))
            # v += lvl lv na / 128 0.86 yo
            g = mul(mul(lv, NA, 12), lvl, 16)                               # Q12 of lv na lvl
            v += mul(mul(g, q(0.86 / 128, 16), 16), yo, 12)

        if s['gate'] > 0 and not (fl & P.FX_NSWEEP) and self.tick % s['gate'] >= (s['gate'] * 69) // 100:
            v = mul(v, q(0.02, 16), 16)
        if self.decay_k:
            v = mul(v, self.decay_g, 16)
            self.decay_g = mul(self.decay_g, self.decay_k, 16)
        if self.fade_d:
            v = mul(v, self.fade_g, 16)
            self.fade_g = max(0, self.fade_g - self.fade_d)
        # the sound's attack and release
        att, rel = self.attack, self.release
        if self.stick < att:
            r = mul(self.stick, self.att_r, 12)                             # Q12 of stick / att
            if self.pon:
                r = q(self.PON_FLOOR, 12) + mul(4096 - q(self.PON_FLOOR, 12), r, 12)
            v = mul(v, r, 12)
        if self.attack_from > 0 and self.stick >= self.attack_from and self.stick - self.attack_from < att:
            v = mul(v, mul(self.stick - self.attack_from, self.att_r, 12), 12)
        if self.stotal - self.stick < rel:
            v = mul(v, mul(self.stotal - self.stick, self.rel_r, 12), 12)
        if self.onset_from <= self.stick < self.onset_from + self.onset:
            v = mul(v, q(self.onset_gain, 12), 12)
        if self.onset_from > 0 and self.stick >= self.onset_from:
            v = mul(v, q(self.release_gain, 12), 12)
        if self.fxburst > 0.0 and self.stick < P.ticks(self.fxbms):
            self.fxblp += self.fxbk * (2.0 * self.noise() / 65536.0 - self.fxblp)
            v += int(65536 * self.fxburst * self.fxblp * (1.0 - self.stick / P.ticks(self.fxbms)))
        if self.lpa > 0.0 and self.stick >= self.lpt:
            v += int(65536 * self.lpa * self.lps * (1.0 - math.exp(-(self.stick - self.lpt) / (P.LP_RISE * RATE / 1000.0))))
            c = self.lpc * self.lpcr - self.lps * self.lpsr
            self.lps = (self.lps * self.lpcr + self.lpc * self.lpsr) * self.lpr
            self.lpc = c * self.lpr
        self.stick += 1
        v = self.output_stage_i(v, s['voiced'] and not (fl & (P.FX_VOICED | P.FX_PULSED)))
        self.hpz = self.hpz + mul(65536 - self.K_HP40, v - self.hpz, 16)
        v -= self.hpz

        # the step to the next tick's frame
        self.tick += 1
        for k in range(P.NTONE):
            self.sF[k] += self.dF[k]
            self.sA[k] += self.dA[k]
        if fl & P.FX_EXPDECAY:
            self.xdif = [mul(d, self.xdk, 16) for d in self.xdif]
        self.sL += self.dL
        self.sNA += self.dNA
        if self.lrk:
            self.lrg = mul(self.lrg, self.lrk, 16)
        if self.tick >= n:
            self.tick = 0
            self.cur += 1
        return v / 65536.0

    def output_stage_i(self, v, voice):
        if self.vol_q is None or self.vol_q[0] != self.volume:
            self.vol_q = (self.volume, q(self.volume_gain(), 12))
        v = mul(v, self.vol_q[1], 12)
        if self.effect:
            v += mul(mul(v, v, 16), q(P.FX_DIST2, 16), 16)
        r = self.noise()                                                    # Q16 of [-0.5, 0.5)
        if voice:
            av = abs(v)
            self.bedhold_i = av if av > self.bedhold_i else mul(self.bedhold_i, q(0.993770, 16), 16)
            v += mul(mul(r, self.bedhold_i, 16), q(0.048, 16), 16)
        elif self.effect:
            self.bed_i += mul(q(P.FX_BED_POLE, 16), v - self.vprev_i - self.bed_i, 16)
            v += mul(mul(r, self.bed_i, 16), q(2 * P.FX_SLEW * self.bscale, 16), 16)
            av = abs(v)
            self.bedhold_i = av if av > self.bedhold_i else mul(self.bedhold_i, q(0.993770, 16), 16)
            v += mul(mul(r, self.bedhold_i, 16), q(2 * (0.048 if self.vbed else 0.024), 16), 16)
        else:
            self.bed_i += mul(q(P.BED_POLE, 16), v - self.vprev_i - self.bed_i, 16)
            v += mul(mul(r, self.bed_i, 16), q(2 * P.SLEW * self.bscale, 16), 16)
        self.vprev_i = v
        return v

    def silence(self, n):
        self.last = None
        self.joined = False
        for _ in range(n):
            self.hpz = mul(self.hpz, self.K_HP40, 16)
            self.out.append(-self.hpz / 65536.0)
        self.ptick = 0
        self.vstarted = False
        self.vcount = 0
        self.nz0 = self.nz1 = 0
        self.nz2 = [0, 0]
        self.hp = [0, 0, 0, 0]


def engine_output(chip):
    """The AtariVox's low pass as the engine runs it: every engine tick (half a chip sample) on the held chip
    sample, its two poles exactly for a held input (Q16), then the zero. 16,052 Hz."""
    fx = Fx.__new__(Fx)
    w = 2.0 * math.pi * P.LPF_FC / RATE
    h = 0.5 / min(P.LPF_Q, 0.499)
    rr = math.sqrt(h * h - 1.0)
    l0, l1 = w * (h - rr), w * (h + rr)
    E0, E1 = q(math.exp(-l0 / 2), 16), q(math.exp(-l1 / 2), 16)
    L4 = q(l1 / (l1 - l0), 16)
    L5 = q(l1 / (2.0 * math.pi * P.LPF_ZERO / RATE), 16)
    z0 = z1 = 0
    out = []
    for c in chip:
        x = int(round(c * 65536))
        for _ in range(2):
            u1 = z0 - x
            z0 = x + mul(u1, E0, 16)
            z1 = x + mul(z1 - x, E1, 16) + mul(mul(u1, L4, 16), E0 - E1, 16)
            out.append((z1 + mul(L5, z0 - z1, 16)) / 65536.0)
    return out


def main():
    out = sys.argv[1]
    codes = [int(x.rstrip(','), 0) for x in sys.argv[2:] if x.rstrip(',')]
    p = Fx(P.load_plans())
    p.xvi = 0
    p.run(codes)
    y = engine_output(p.out)
    # the Pocket holds each engine sample: written at 16,052 Hz, rounded to the WAV's integer rate
    with wave.open(out, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(round(TICK_RATE)))
        w.writeframes(struct.pack('<%dh' % len(y), *(max(-32767, min(32767, int(v * 32767))) for v in y)))


if __name__ == '__main__':
    main()
