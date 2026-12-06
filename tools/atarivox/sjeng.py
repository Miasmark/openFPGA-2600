#!/usr/bin/env python3
"""The engine's specification (docs/ATARIVOX.md, "The port"): sjport.py's
planner in integers, reading nothing but the data ROM (vox_rom2.py), and
sjfx.py's integer synthesizer playing what it plans: the step before the
engine's program (voxsrc.py), which takes it further.

  sjeng.py [--trace] OUT.wav CODES...

The planner, as the engine runs it:
- a sound's plan from the ROM (PLAN_INDEX: alone, after a pause, after a
  voiced sound, after an unvoiced one; COPY_INDEX: a Repeat copy), its
  segments' lengths scaled by the Speed laws (SF_* tables, Q16), Fast,
  Slow and rule 8 (PITCHF), rounded half up; a glide's hold and move and
  the common transition kept as the reference keeps them;
- frames by reference: a ROM frame (Bend added to F1-F3 when it is loaded,
  for speech) or one built in data memory (already bent): where the voice
  is, a stop's bar, quiet and ramp frames;
- the joins and rules 15, 17, 18, 19, 33 with the ERB table (Q12, 16 Hz
  steps, interpolated) and the stops' rules 1-7, all in integer
  milliseconds (Q12) turned to ticks by one multiply (x 8.026).

MIT licence, as the rest of the Pocket port's own code.
"""
import math
import os
import struct
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sjport as P                                          # noqa: E402
import sjfx as X                                            # noqa: E402
import vox_rom2 as V                                        # noqa: E402

K_VOWEL, K_GLIDE, K_NASAL, K_VFRIC, K_FRIC, K_STOP, K_VSTOP, K_AFFR = range(8)
F_EXT, F_VOICED = 0x10000, 0x20000
TK = int(round(8.026 * 65536))                              # ms Q12 x TK >> 16 = ticks Q12
FAST_Q, SLOW_Q, SLOWV_Q = 43691, 87381, 84541               # x2/3, x4/3, x1.29 (Q16)


def mul(a, b, sh):
    """The engine's multiply, its operands checked to fit (the planner never relies on them wrapping)."""
    X.chk(a, 'mul a')
    X.chk(b, 'mul b')
    return X.mul(a, b, sh)


def sx(x, bits):
    x &= (1 << bits) - 1
    return x - (1 << bits) if x >> (bits - 1) else x


def tk(ms_q12):
    """Ticks for ms (Q12), rounded."""
    return (mul(ms_q12, TK, 16) + 2048) >> 12


def rnd_mul(n, f_q16):
    """round(n x f), f Q16: (2 n f >> 16, + 1) >> 1."""
    return (mul(2 * n, f_q16, 16) + 1) >> 1


def rdiv(a, b):
    """round(a / b), a >= 0, b > 0: the division routine."""
    return (2 * a + b) // (2 * b)


class Eng(X.Fx):
    def __init__(self):
        self.R, self.S = V.build()
        super().__init__(P.load_plans())
        self.after_reset = False

    # ------------------------------------------------------------ the ROM
    def r(self, addr):
        return self.R[addr]

    def rs(self, addr):
        return sx(self.R[addr], 20)

    def af(self, i, field):
        """Allophone i's table field (signed where the table is)."""
        v = self.R[self.S['ALLO'] + V.A_WORDS * i + V.A[field]]
        return sx(v, 20) if field in ('lv', 'og', 'rl', 'bl') else v

    def erb(self, f_q2):
        """ERB of f (1/4 Hz), Q12: the table on 16 Hz steps, interpolated."""
        f_q2 = max(0, min(f_q2, 4095 * 4))
        i, fr = f_q2 >> 6, f_q2 & 63
        e0, e1 = self.r(self.S['ERB'] + i), self.r(self.S['ERB'] + i + 1)
        return e0 + (((e1 - e0) * fr) >> 6)

    def bend_q2(self):
        return 4 * sx(self.r(self.S['BEND'] + self.bend), 20)

    def sf(self, table, speed=None):
        return self.r(self.S[table] + (self.speed if speed is None else speed))

    def frame_rom(self, addr, effect):
        """A ROM frame as integers: f (1/4 Hz) x5, a (1/64) x5, lv (Q16), nf, nw, na (1/64); speech frames bent."""
        w = [self.r(addr + k) for k in range(10)]
        f = w[0:3] + ([self.r(addr + 10), self.r(addr + 11)] if effect else [0, 0])
        a = w[3:6] + ([self.r(addr + 12), self.r(addr + 13)] if effect else [0, 0])
        if not effect:
            b = self.bend_q2()
            f = [x + b if x > 0 and k < 3 else x for k, x in enumerate(f)]
        return {'f': f, 'a': a, 'lv': w[6], 'nf': w[7], 'nw': w[8], 'na': w[9]}

    def allo_frame(self, i, second=False):
        """The reference's allo_frame from the table, bent, as integers."""
        if self.af(i, 'kind') == K_GLIDE:
            return self.allo_frame(self.af(i, 'f2') if second else self.af(i, 'f1'))
        g = [self.r(self.S['ALLOG'] + 3 * i + k) for k in range(3)] if second else [0, 0, 0]
        fs = g if g[0] else [self.af(i, 'f1'), self.af(i, 'f2'), self.af(i, 'f3')]
        b = self.bend_q2()
        return {'f': [x * 64 + b if x > 0 else 0 for x in fs] + [0, 0],
                'a': [self.af(i, 'a1') * 64, self.af(i, 'a2') * 64, self.af(i, 'a3') * 64, 0, 0],
                'lv': self.r(self.S['DB40'] + 64 + self.af(i, 'lv')), 'nf': self.af(i, 'nf') * 16,
                'nw': self.af(i, 'nw') * 16, 'na': self.af(i, 'na') * 64}

    @staticmethod
    def fcopy(fr):
        return {'f': list(fr['f']), 'a': list(fr['a']), 'lv': fr['lv'], 'nf': fr['nf'], 'nw': fr['nw'], 'na': fr['na']}

    @staticmethod
    def to_float(fr):
        """The frame as sjfx.py's synthesizer takes it."""
        return {'f': [x / 4.0 for x in fr['f']], 'a': [x / 64.0 for x in fr['a']], 'lv': fr['lv'] / 65536.0,
                'nf': fr['nf'], 'nw': fr['nw'], 'na': fr['na'] / 64.0}

    def params(self, addr):
        """A parameter block, decoded from its mask."""
        mask = self.r(addr) | (self.r(addr + 1) << 16)
        out, k = {}, addr + 2
        for i, name in enumerate(V.PARAM_KEYS):
            if mask >> i & 1:
                out[name] = sx(self.r(k), 20)
                k += 1
            else:
                out[name] = 0
        return out

    def read_plan(self, addr, effect):
        n, pblock = self.r(addr), self.r(addr + 1)
        segs, k = [], addr + 2
        for _ in range(n):
            ticks, flags, fa, fb = (self.r(k + j) for j in range(4))
            k += 4
            g = {'ticks': ticks, 'flags': flags & 0xFFFF, 'voiced': 1 if flags & F_VOICED else 0, 'gate': 0,
                 'pa': 0, 'pb': 0, 'lr': 0, 'from': self.frame_rom(fa, effect), 'to': self.frame_rom(fb, effect)}
            if flags & F_EXT:
                g['gate'], g['pa'], g['pb'], g['lr'] = self.r(k), self.rs(k + 1), self.rs(k + 2), self.rs(k + 3)
                k += 4
            segs.append(g)
        return segs, self.params(pblock)

    def kind(self, code):
        return self.af(code - 128, 'kind') if 128 <= code <= 199 else -1

    def first_frame(self, code):
        return self.read_plan(self.r(self.S['PLAN_INDEX'] + 4 * (code - 128)), code >= 200)[0][0]['to']

    # ------------------------------------------------------------ the planner
    def length_factor_q(self, kind):
        sp = self.speed
        if kind in (K_VOWEL, K_GLIDE) or (kind == K_NASAL and sp > 118) or (kind == K_VFRIC and sp > 115):
            f = self.sf('SF_STEP') if sp > 115 else self.sf('SF_LOW') if sp < 114 else self.sf('SF_FX')
        else:
            f = 65536 if sp > 114 else self.sf('SF_SPEECH')
        if kind in (K_STOP, K_AFFR) or (kind == K_VSTOP and not self.slow):
            return f
        if kind == K_VSTOP:
            return mul(f, SLOW_Q, 16)
        if self.fast:
            f = mul(f, FAST_Q, 16)
        if self.slow:
            f = mul(f, SLOWV_Q if kind == K_VOWEL else SLOW_Q, 16)
        return f

    def sfs(self):
        """speed_factor(False) x Slow, Q16."""
        f = self.sf('SF_SPEECH')
        return mul(f, SLOW_Q, 16) if self.slow else f

    def prepare(self, code, nxt, copy=False):
        effect = code >= 200
        idx = code - 128
        kind = self.kind(code)
        ctx = None
        base = self.S['PLAN_INDEX'] + 4 * idx
        if copy:
            addr = self.r(self.S['COPY_INDEX'] + idx)
        else:
            addr = self.r(base)
            if not effect and kind not in (K_VOWEL, K_GLIDE) and idx not in P.LIQUIDS:
                c = 1 if self.after_pause else (2 if self.last_voiced else 3) if (self.joined and self.last is not None) else 0
                if c and self.r(base + c):
                    addr = self.r(base + c)
                    ctx = c
        segs, prm = self.read_plan(addr, effect)
        lf = self.sf('SF_FX') if effect else self.length_factor_q(kind)
        plan = [g['ticks'] for g in segs]
        T0 = sum(plan)
        T1 = max(1, rnd_mul(T0, lf))
        if not effect and kind in (K_VOWEL, K_GLIDE) and self.pitch > 88:
            T1 = rnd_mul(T1, self.r(self.S['PITCHF'] + self.pitch))
        new = [max(1, rnd_mul(t, lf)) for t in plan]
        if not effect and not copy and ctx is None and len(plan) >= 2 and T1 != T0:
            new = [max(1, rdiv(t * T1, T0)) for t in plan]
            tr0 = plan[0]
            if kind == K_GLIDE and len(plan) == 4:
                hold, move = rdiv(T1 * (plan[0] + plan[1]), T0), rdiv(T1 * plan[2], T0)
                new = [min(tr0, hold - 1), hold - min(tr0, hold - 1), move, T1 - hold - move]
            elif kind != K_VOWEL and len(plan) == 2:
                new = [min(tr0, T1 - 1), T1 - min(tr0, T1 - 1)]
        for g, nt in zip(segs, new):
            g['ticks'] = max(1, nt)
        if not effect and not copy and kind in (K_STOP, K_VSTOP):
            segs = self.build_stop(code, nxt, prm)
            ctx = 'stop'
        if self.joined and not effect:
            prm['attack'] = 0
            prm['pon'] = 0
            if self.last is not None and sum(self.last['a'][:3]) > 0 and segs and ctx is None:
                f0 = segs[0]['from']
                for k in range(3):
                    f0['f'][k] = self.last['f'][k]
                    f0['a'][k] = self.last['a'][k]
                f0['lv'] = self.last['lv']
        if kind == K_VOWEL and not copy and len(segs) == 2 and not effect:
            f0, tgt = segs[0]['from'], segs[0]['to']
            de = 0
            if self.joined and self.last is not None and sum(self.last['a'][:3]) > 0:
                de = max(abs(self.erb(f0['f'][q]) - self.erb(tgt['f'][q])) for q in range(2))
            ms = max(5 * de, 25 * 4096)
            tr = tk(mul(ms, self.sfs(), 16))
            tot = segs[0]['ticks'] + segs[1]['ticks']
            tr = min(tr, tot - 1)
            segs[0]['ticks'], segs[1]['ticks'] = tr, tot - tr
        self.joined = False
        if nxt is not None and not effect and segs:
            kc = kind
            nk = self.kind(nxt) if nxt <= 199 else -1
            both = segs[-1]['voiced'] and kc not in (K_STOP, K_VSTOP) and nxt <= 199 and nk not in (K_FRIC, K_STOP)
            cut = 0 if (nxt == code or kc == K_STOP) else tk((30 if both else 15) * 4096)
            if nxt == 191 and not (140 <= code <= 144) and not self.slow_next:
                cut = 0
            if both and nxt <= 199:
                if 140 <= code <= 144 and nk == K_VOWEL:
                    cut = tk(mul((22 if code == 140 else 13) * 4096, self.sfs(), 16))
                elif 140 <= nxt <= 144 and kc == K_VOWEL:
                    cut = tk(mul(15 * 4096, self.sfs(), 16))
            vg = lambda k, i: k in (K_VOWEL, K_GLIDE) or i in (19, 20)
            crossing = False
            if both and nxt != code and vg(kc, idx) and nxt <= 199 and vg(nk, nxt - 128):
                a = segs[-1]['to']['f']
                b = self.first_frame(nxt)['f']
                d = mul(abs(self.erb(a[0]) - self.erb(b[0])), 39322, 16) + abs(self.erb(a[1]) - self.erb(b[1]))
                term = self.rs(self.S['ALLOJ'] + idx) + (0 if idx in (19, 20) else self.rs(self.S['ALLOJ'] + nxt - 128))
                ms = 64 * 4096 - mul(d, 7 * 4096 + 2048, 12) + term * 4096                  # 64 - 7.5 d + terms, Q12
                ms = mul(ms, self.sf('SF_SPEECH'), 16)
                if ms >= 0:
                    cut = tk(ms)
                    crossing = True
                else:
                    cut = 0
                    segs[-1]['ticks'] += tk(-ms)
            if kc == K_VSTOP and code not in (178, 179) and nxt != code and nk in (K_VOWEL, K_GLIDE):
                d = abs(self.erb(segs[-1]['to']['f'][1]) - self.erb(self.first_frame(nxt)['f'][1]))
                extra = mul(30 * 4096 - 10 * d, self.sf('SF_SPEECH'), 16)
                if extra > 0:
                    cut += tk(extra)
                elif code != 171:
                    segs[-1]['ticks'] += tk(-extra)
            if cut > 0 and segs[-1]['ticks'] > cut + 1:
                segs[-1]['ticks'] -= cut
            elif crossing and cut > 0 and len(segs) > 1 and sum(g['ticks'] for g in segs) > cut + tk(20 * 4096):
                left = cut
                while left > 0 and segs:
                    if segs[-1]['ticks'] > left:
                        segs[-1]['ticks'] -= left
                        left = 0
                    else:
                        left -= segs[-1]['ticks']
                        segs.pop()
            prm['release'] = 0
            self.joined = True
        # to the synthesizer: frames as it takes them, the parameters by their names
        out = []
        for g in segs:
            g = dict(g)
            g['from'], g['to'] = self.to_float(g['from']), self.to_float(g['to'])
            g['pa'], g['pb'], g['lr'] = g['pa'] / 256.0, g['pb'] / 256.0, g['lr'] / 256.0
            out.append(g)
        fprm = dict(prm)
        for k in ('wfloor', 'thump', 'thk', 'nhk', 'lpa', 'lpr', 'lpc', 'lps', 'lpcr', 'lpsr', 'fxburst', 'fxbk',
                  'fxhpk', 'bscale'):
            fprm[k] = prm[k] / 65536.0
        fprm['onset_gain'] = prm['onset_gain'] / 4096.0
        fprm['release_gain'] = prm['release_gain'] / 4096.0
        fprm['ndk'] = math.exp(prm['ndk'] / 65536.0) if prm['ndk'] else 0.0
        fprm['fxbms'] = prm['fxbms'] * 1000.0 / P.RATE
        fprm['wobr'] = fprm['wobd'] = 0.0
        fprm['neq'], fprm['eq'] = 0, []
        return out, fprm, effect

    def build_stop(self, code, nxt, prm):
        i = code - 128
        kind = self.af(i, 'kind')
        silent = {'f': [0] * 5, 'a': [0] * 5, 'lv': 65536, 'nf': 0, 'nw': 0, 'na': 0}
        frm = self.fcopy(self.last) if (self.joined and self.last is not None and sum(self.last['a'][:3]) > 0) else self.fcopy(silent)
        voiced_from = sum(frm['a'][:3]) + frm['na'] > 0
        tgt = self.allo_frame(i)
        t2 = self.allo_frame(i, True)
        ms = self.af(i, 'ms') * 5 * 4096
        if kind == K_VSTOP and self.slow:
            ms = mul(ms, SLOW_Q, 16)
        rel = tk(ms if self.speed > 114 else mul(ms, self.sf('SF_SPEECH'), 16))
        gone = self.fcopy(silent)
        if kind == K_VSTOP:
            gone = {'f': tgt['f'][:3] + [0, 0], 'a': [tgt['a'][0], mul(tgt['a'][1], 7864, 16), mul(tgt['a'][2], 7864, 16), 0, 0],
                    'lv': mul(tgt['lv'], self.r(self.S['DB40'] + 64 + self.af(i, 'bl')), 16), 'nf': 0, 'nw': 0, 'na': 0}
            if 46 <= i <= 49:
                gone['a'][1], gone['a'][2] = mul(tgt['a'][1], 3277, 16), mul(tgt['a'][2], 3277, 16)
                gone['nf'], gone['nw'], gone['na'] = 1000, 800, 4 * 64
            if i in (42, 43):
                gone['a'][1] = gone['a'][2] = 0
                gone['nf'], gone['nw'], gone['na'] = 1800, 1400, 6 * 64
        bar = frm if not (kind == K_VSTOP and not voiced_from) else gone
        clms = self.af(i, 'cl') or 30
        if kind == K_VSTOP and not voiced_from and nxt is not None and not self.slow_next and not self.slow and clms > 30:
            clms = 30
        if voiced_from and clms < 45:
            clms = 45
        if kind == K_VSTOP and voiced_from and i == 47:
            clms += 13
        if kind == K_STOP and self.after_pause:
            clms += 15
        last_nasal = 140 <= self.prev_code <= 144
        if i in (66, 67) and last_nasal and voiced_from:
            clms += 15
        if kind == K_STOP and self.slow and voiced_from and (nxt is None or i != 63):
            clms += 20
        nasal_join = kind == K_VSTOP and last_nasal and voiced_from
        clq = clms * 4096
        if nasal_join:
            clms = 38 + (10 if i in (46, 47, 50, 51) and not self.slow else 0) + (40 if self.prev_code == 143 else 0)
            clq = mul(clms * 4096, SLOW_Q, 16) if self.slow else clms * 4096
        closure = tk(mul(clq, self.sf('SF_SPEECH'), 16))
        segs = []

        def seg(n, fa, fb, v):
            if n > 0:
                segs.append({'ticks': n, 'voiced': 1 if v else 0, 'gate': 0, 'flags': 0, 'pa': 0, 'pb': 0, 'lr': 0,
                             'from': self.fcopy(fa), 'to': self.fcopy(fb)})
        if i == 43 and not voiced_from:
            ev = self.fcopy(gone)
            ev['a'][0] = mul(gone['a'][0], 9830, 16)
            seg(tk(9 * 4096), ev, ev, True)
            seg(tk(2 * 4096), silent, silent, False)
        if nasal_join:
            quiet = self.fcopy(gone)
            quiet['lv'] = mul(gone['lv'], 10387, 16)                           # 16 dB under
            quiet['a'][0] = mul(quiet['a'][0], 19661, 16)
            quiet['a'][1] = mul(quiet['a'][1], 163840, 16)
            quiet['a'][2] = mul(quiet['a'][2], 163840, 16)
            quiet['f'][1] = mul(bar['f'][1], 60293, 16)
            quiet['f'][2] = mul(bar['f'][2], 53740, 16)
            fade = mul(closure, 42684, 16)
            seg(fade, bar, quiet, True)
            seg(closure - fade, quiet, quiet, True)
        elif kind == K_STOP and sum(bar['a'][:3]) + bar['na'] > 0 and closure > tk(10 * 4096) + 1:
            seg(tk(10 * 4096), bar, gone, sum(bar['a'][:3]) > 0)
            seg(closure - tk(10 * 4096), gone, gone, False)
        else:
            seg(closure, bar, gone, kind == K_VSTOP or sum(bar['a'][:3]) > 0)
        nasal_ramp = False
        if nasal_join and rel > tk(10 * 4096) + 1:
            low = self.fcopy(tgt)
            low['lv'] = mul(tgt['lv'], 20724, 16)                              # 10 dB down
            seg(tk(10 * 4096), low, tgt, True)
            seg(rel - tk(10 * 4096), tgt, t2, True)
            nasal_ramp = True
        else:
            seg(rel, tgt, t2, kind == K_VSTOP)
        prm['onset'] = 0 if nasal_ramp else tk(self.af(i, 'ob') * 4096)
        prm['onset_from'] = sum(g['ticks'] for g in segs[:-1])
        rl = self.af(i, 'rl')
        prm['release_gain'] = self.r(self.S['DB40'] + 64 + rl) >> 4 if rl and prm['onset_from'] > 0 else 4096
        if kind == K_VSTOP and not voiced_from:
            prm['attack'] = tk(3 * 4096)
        if prm['onset'] > 0:
            prm['attack'] = 0
        if kind == K_VSTOP and self.af(i, 'ba') and not voiced_from:
            prm['attack'] = tk(self.af(i, 'ba') * 4096)
        return segs

    # ------------------------------------------------------------ the voice's position, as integers
    def tick_one(self):
        """sjfx.py's tick; where the voice is kept as the planner reads it (F Q12 Hz to 1/4 Hz, A and NA Q12 to 1/64,
        lv Q12 to Q16)."""
        v = super().tick_one()
        L = self.last
        h = lambda x, sh: (int(round(x * 4096)) + (1 << (sh - 1))) >> sh
        self.last = {'f': [h(x, 10) for x in L['f']], 'a': [h(x, 6) for x in L['a']],
                     'lv': int(round(L['lv'] * 4096)) << 4, 'nf': L['nf'], 'nw': L['nw'], 'na': h(L['na'], 6)}
        return v

    def pause_ticks(self, ticks):
        self.joined = False
        self.after_pause = self.had_sound
        self.silence(ticks)

    # ------------------------------------------------------------ the code stream (sjport.py's run, its pauses in integers)
    def run(self, codes):
        i = 0
        n = len(codes)
        repeat = 0

        def next_sound(j):
            while j < n:
                c = codes[j]
                if c >= 128 and c != 255:
                    return c
                if c <= 6 or c == 30:
                    return None
                j += 2 if 20 <= c <= 30 else 1
            return None
        while i < n:
            c = codes[i]
            if 20 <= c <= 30:
                x = codes[i + 1] if i + 1 < n else 0
                i += 2
                if c == 20: self.volume = min(x, 127)
                elif c == 21: self.speed = min(x, 127)
                elif c == 22: self.pitch = x
                elif c == 23: self.bend = min(x, 15)
                elif c == 26: repeat = x
                elif c == 30:
                    self.pause_ticks(tk(10 * x * 4096))
                continue
            i += 1
            if c <= 6:
                f = self.sf('SF_STEP') if self.speed > 115 else self.sf('SF_FX')
                self.pause_ticks(tk(mul(P.PAUSE_MS[c] * 4096, f, 16)))
            elif c == 7:
                self.fast = True
            elif c == 8:
                self.slow = True
            elif c == 31:
                self.volume, self.speed, self.pitch, self.bend = 96, 114, 88, 5
            elif 128 <= c <= 254:
                nxt = next_sound(i)
                j = i
                self.slow_next = False
                while j < n and codes[j] < 128:
                    if codes[j] == 8:
                        self.slow_next = True
                    j += 2 if 20 <= codes[j] <= 30 else 1
                copies = max(repeat, 1) if c <= 199 else 1
                repeat = 0
                for k in range(copies):
                    later = c if k < copies - 1 else nxt
                    again = k > 0 or (self.joined and self.prev_code == c and c <= 199)
                    segs, prm, eff = self.prepare(c, later, copy=again and c <= 199)
                    self.play(segs, prm, eff, c)
                self.prev_code = c
                self.last_voiced = bool(segs and segs[-1]['voiced'])
                self.after_pause = False
                self.had_sound = True
                self.fast = self.slow = False
                if not self.joined:
                    self.silence(0)
        self.silence(tk(100 * 4096))


def main():
    trace = sys.argv[1] == '--trace'
    if trace:
        del sys.argv[1]
    out = sys.argv[1]
    codes = [int(x.rstrip(','), 0) for x in sys.argv[2:] if x.rstrip(',')]
    e = Eng()
    e.trace = trace
    e.run(codes)
    y = X.engine_output(e.out)
    with wave.open(out, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(round(X.TICK_RATE)))
        w.writeframes(struct.pack('<%dh' % len(y), *(max(-32767, min(32767, int(v * 32767))) for v in y)))


if __name__ == '__main__':
    main()
