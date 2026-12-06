#!/usr/bin/env python3
"""The port of the reference SpeakJet model (speakjet_ref/, Andrew Davie's
library, measured from two real AtariVoxes) into the shape the engine can
run (docs/ATARIVOX.md, "The port"). It is the engine's specification: the
program (voxprog.py) is to match it as the old one matched sjsynth.py, and
score_vs_ref.py measures it against the reference.

  sjport.py OUT.wav CODES...

Two parts, as in the engine:

- **Plans** (sj_plans.json, which speakjet_ref/build.sh makes with
  dump_plans.c): every sound's
  segments as the reference plans it played alone at the default controls -
  the frames it moves between (three formants and their levels, a noise
  band, a level), lengths in ticks, voicing and flags - and its own
  parameters (attack, release, onset, the noise's high pass, a stop's low
  pulse, an effect's burst, wobble and peaking filters). These become data
  in the engine's ROM.
- **At run time** (what the engine computes): the controls (Speed, Pitch,
  Bend, Volume, Fast, Slow), sounds joining one another (a sound that
  follows straight on starts from where the last left the formants, without
  its attack, and the one before ends without its release, its tail cut by
  the overlap), Repeat copies, pauses, and every chip sample: the reference's
  tick() (the voice's pulse, its formants restarting each period, the
  noise band's resonator and high pass, the effects' tones) and output
  stage, at its 8,026 Hz, then the AtariVox's low pass (two poles at 1,609 Hz
  and the zero), sampled at 48 kHz as the reference's "atarivox" output.

The reference's special rules (its audit switches) are left out in this
first step: score_vs_ref.py's "ref:<mask>" shows what they are worth.

MIT licence, as the rest of the Pocket port's own code.
"""
import json
import math
import os
import struct
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
RATE = 8026.0
NOMINAL = 8000.0
OUT_RATE = 48000

# the reference's constants (speakjet.c, struct tune T and the #defines)
ENV_RISE, ENV_FALL = 0.5, 58.0
LPF_FC, LPF_Q, LPF_ZERO = 1609.0, 0.462, 14000.0
TRANSITION, OVERLAP, OVERLAP_V = 25.0, 15.0, 30.0
SPEED_A, SPEED_B, FX_SPEED_A, FX_SPEED_B = 162.0, 48.0, 147.0, 33.0
FAST, SLOW = 2.0 / 3.0, 4.0 / 3.0
BEND_HZ = 44.0
PAUSE_MS = [20, 90, 188, 648, 15, 30, 59]
DECAY_DB = 35.0
SLEW, BED_POLE, FX_SLEW, FX_BED_POLE = 0.078, 0.6909588478246612, 0.0468, 0.5
FX_OUT_HP, FX_DIST2 = 40.0, 0.07
THUMP_MS, LP_RISE = 16.0, 25.0
WANDER_DEPTH, WANDER_RATE = 0.015, 0.055
AM_STEADY, AM_DEPTH, AM_RATE = 0.006, 0.1, 0.05
NSWEEP_HPK = 1.0 / (1.0 + 2.0 * math.pi * 150.0 / 8000.0)
K_VOWEL, K_GLIDE, K_NASAL, K_VFRIC, K_FRIC, K_STOP, K_VSTOP, K_AFFR = range(8)
FX_VOICED, FX_EXP, FX_DECAY, FX_BUMP, FX_EXPDECAY, FX_NSWEEP, FX_PULSED, FX_FADE = 1, 2, 4, 8, 16, 32, 64, 128
FX_ALL, FX_WANDER, FX_SHAPE, FX_SINE, FX_TRI, FX_SQUARE = 256, 512, 3072, 1024, 2048, 3072
FX_ONE, FX_BUZZ, FX_SMOOTH = 4096, 8192, 16384
NTONE = 5
XORSHIFT = os.environ.get('SJ_NOISE') == 'xorshift'
JOIN_A, JOIN_K, JOIN_W1 = 64.0, 7.5, 0.6
# alloj: a few allophones' own join terms, ms (index, term + 128)
ALLOJ = {1: 144 - 128, 4: 140 - 128, 8: 127 - 128, 9: 119 - 128, 20: 112 - 128}   # IH AY AW OW RR
LIQUIDS = (17, 18, 19, 20)          # LE LO WW RR, kind K_NASAL in the tables


def erb(f):
    return 21.4 * math.log10(1.0 + 0.00437 * f)


def ticks(ms):
    return int(ms * RATE / 1000.0 + 0.5)


def sin2pi(x):
    return math.sin(2.0 * math.pi * x)


FIELDS = ('kind ms f1 f2 f3 a1 a2 a3 nf nw na cp lv cb ob og cl rl wf rr tc th ba bl aa hp nd gh gm '
          'pa pt pf pd pp').split()
KINDS = {'K_VOWEL': 0, 'K_GLIDE': 1, 'K_NASAL': 2, 'K_VFRIC': 3, 'K_FRIC': 4, 'K_STOP': 5, 'K_VSTOP': 6, 'K_AFFR': 7}
# the reference's stop constants (speakjet.c)
CLOSURE, JOIN_CLOSURE, FRIC_RAMP = 30.0, 45.0, 3.0
NASAL_BAR, NASAL_FADE, NASAL_CLOSURE, NASAL_RAMP, NASAL_RAMP_FROM = 0.15848931924611134, 0.6513, 38.0, 10.0, 0.316228
BAR_UP, ABAR_UP = 0.12, 0.05
BAR_NF, BAR_NW, BAR_NA = 1000.0, 800.0, 4.0
LBAR_NF, LBAR_NW, LBAR_NA = 1800.0, 1400.0, 6.0
BO_PRE, BO_PRE_F1, BO_PRE_GAP = 9.0, 0.15, 2.0
HZ_STEP, MS_STEP = 16, 5


def load_tables():
    """The reference's allophone table and allog (a voiced stop's release formants), from its source."""
    import re
    path = os.path.join(HERE, 'speakjet_ref', 'src', 'speakjet_tables.c')
    if not os.path.exists(path):
        import subprocess
        subprocess.run([os.path.join(HERE, 'speakjet_ref', 'build.sh')], check=True, stdout=subprocess.DEVNULL)
    t = open(path).read()
    body = t[t.index('allophones[72] = {'):]
    rows = re.findall(r'\{(K_[A-Z]+),([^}]*)\}', body[:body.index('};')])
    allo = []
    for k, rest in rows:
        v = [KINDS[k]] + [int(x) for x in rest.split(',') if x.strip()]
        allo.append(dict(zip(FIELDS, v)))
    assert len(allo) == 72
    g = re.search(r'allog\[\d+\]\[4\] = \{(.*?)\};', t).group(1)
    allog = {int(a): (int(b), int(c), int(d)) for a, b, c, d in re.findall(r'\{(\d+), (\d+), (\d+), (\d+)\}', g)}
    return allo, allog


def load_plans():
    path = os.path.join(HERE, 'sj_plans.json')
    if not os.path.exists(path):
        import subprocess
        subprocess.run([os.path.join(HERE, 'speakjet_ref', 'build.sh')], check=True, stdout=subprocess.DEVNULL)
    return json.load(open(path))['sounds']


def frame_copy(f):
    return {'f': list(f['f']), 'a': list(f['a']), 'lv': f['lv'], 'nf': f['nf'], 'nw': f['nw'], 'na': f['na']}


def lerp(a, b, t):
    return a + (b - a) * t


class Port:
    def __init__(self, plans):
        self.plans = plans
        self.allo, self.allog = load_tables()
        self.volume, self.speed, self.pitch, self.bend = 96, 114, 88, 5
        self.fast = self.slow = False
        self.rnd = 0x12345678
        self.rng = 0x2545F491
        self.rng2 = 0x9E3779B9
        self.rnj = 0x9E3779B9
        self.last = None            # the frame the voice is at
        self.last_voiced = False    # the last sound ended voiced
        self.after_pause = False    # a pause since the last sound (and a sound before it)
        self.had_sound = False
        self.prev_code = -1
        self.joined = False
        self.out = []               # chip samples
        # synthesizer state
        self.phase = [0.0] * NTONE
        self.period = self.ptick = 0
        self.vstarted = False
        self.vcount = 0
        self.venv = 1.0
        self.xv = 0.0
        self.xa = [0.0] * NTONE
        self.fsl = [0.0] * NTONE
        self.ftg = [0.0] * NTONE
        self.fsa = [0.0] * NTONE
        self.fsn = [0] * NTONE
        self.fslon = self.fsv = 0
        self.nz = [0.0, 0.0]
        self.nz2 = [0.0, 0.0]
        self.nhp = [0.0] * 4
        self.bzbuf = [0.0] * 1024
        self.bzpos = self.bzclk = 0
        self.vbuzz = 0.0
        self.eqz = [[0.0, 0.0] for _ in range(3)]
        self.wander = self.am = 0.0
        self.wobph = 0.0
        self.bed = self.vprev = self.bedhold = self.lastr = 0.0
        self.vbed = False
        self.fxhpz = 0.0
        self.trace = False

    # ------------------------------------------------------------ random
    def r(self):
        if XORSHIFT:
            # the engine's noise source (sjfx.py): for comparing the integer model with this one sample by sample
            x = self.rng
            x ^= (x << 13) & 0xFFFFFFFF
            x ^= x >> 17
            x ^= (x << 5) & 0xFFFFFFFF
            self.rng = x
            return ((x >> 16) - 32768) / 65536.0
        self.rnd = (self.rnd * 1664525 + 1013904223) & 0xFFFFFFFF
        return (self.rnd >> 8) * (1.0 / 16777216.0) - 0.5

    def rj(self):
        if XORSHIFT:
            x = self.rng2
            x ^= (x << 13) & 0xFFFFFFFF
            x ^= x >> 17
            x ^= (x << 5) & 0xFFFFFFFF
            self.rng2 = x
            return ((x >> 16) - 32768) / 65536.0
        self.rnj = (self.rnj * 1664525 + 1013904223) & 0xFFFFFFFF
        return (self.rnj >> 8) * (1.0 / 16777216.0) - 0.5

    # ------------------------------------------------------------ controls
    def speed_factor(self, effect):
        if effect:
            return (FX_SPEED_A - self.speed) / FX_SPEED_B
        return (SPEED_A - self.speed) / SPEED_B

    def speed_step(self):
        return (155.9 - self.speed) / 47.4

    def length_factor(self, kind):
        """A sound's length against its plan (played at Speed 114, no Fast or Slow): the reference's play_allophone
        and modified_ms laws, applied to the whole plan."""
        if kind in (K_VOWEL, K_GLIDE) or (kind == K_NASAL and self.speed > 118) or (kind == K_VFRIC and self.speed > 115):
            if self.speed > 115:
                f = self.speed_step()
            elif self.speed < 114:
                f = (149.3 - self.speed) / 35.3
            else:
                f = self.speed_factor(True)
            f /= (FX_SPEED_A - 114) / FX_SPEED_B     # the plan was made at 114
        else:
            f = 1.0 if self.speed > 114 else self.speed_factor(False) / self.speed_factor_at(114)
        if kind in (K_STOP, K_AFFR) or (kind == K_VSTOP and not self.slow):
            return f
        if kind == K_VSTOP:
            return f * SLOW
        if self.fast:
            f *= FAST
        if self.slow:
            f *= 1.29 if kind == K_VOWEL else SLOW
        return f

    @staticmethod
    def speed_factor_at(sp):
        return (SPEED_A - sp) / SPEED_B

    def bend_hz(self):
        return BEND_HZ * (self.bend - 5) + (BEND_HZ / 2 if self.bend < 5 else 0.0)

    def volume_gain(self):
        db = [-15.5, -1.3, -1.1, 0.0, 2.2]
        at = [16, 32, 64, 96, 127]
        v = self.volume
        if v <= 0:
            return 0.0
        if v < at[0]:
            d = db[0] - (at[0] - v) * 0.6
        else:
            i = 0
            while i < 3 and v > at[i + 1]:
                i += 1
            d = db[i] + (db[i + 1] - db[i]) * (v - at[i]) / (at[i + 1] - at[i])
        return 10 ** (d / 20.0)

    # ------------------------------------------------------------ plans at run time
    def allo_frame(self, i, second=False):
        """The reference's allo_frame: allophone i's target (second: a voiced stop's release end, or a glide's)."""
        a = self.allo[i]
        if a['kind'] == K_GLIDE:
            return self.allo_frame(a['f2'] if second else a['f1'])
        bh = self.bend_hz()
        g = self.allog.get(i) if second else None
        fs = g if g else (a['f1'], a['f2'], a['f3'])
        bent = lambda hz: hz + bh if hz > 0 else 0.0
        return {'f': [bent(x * HZ_STEP) for x in fs] + [0.0, 0.0], 'a': [a['a1'], a['a2'], a['a3'], 0.0, 0.0],
                'lv': 10 ** (a['lv'] / 40.0), 'nf': a['nf'] * HZ_STEP, 'nw': a['nw'] * HZ_STEP, 'na': a['na']}

    def build_stop(self, code, nxt, prm):
        """A stop as the reference's add_stop builds it: the closure (its length from the sound before, Speed and the
        rules 1-7), then the release from the table."""
        i = code - 128
        a = self.allo[i]
        silent = {'f': [0.0] * NTONE, 'a': [0.0] * NTONE, 'lv': 1.0, 'nf': 0.0, 'nw': 0.0, 'na': 0.0}
        # where the voice is (the reference's from_frame): the last frame if it was voiced; after a hiss, or from
        # silence, nothing
        frm = frame_copy(self.last) if (self.joined and self.last is not None and sum(self.last['a'][:3]) > 0) else frame_copy(silent)
        voiced_from = sum(frm['a'][:3]) + frm['na'] > 0
        tgt = self.allo_frame(i)
        t2 = self.allo_frame(i, True)
        # the release: the table's length, Speed below 114 only, a voiced stop's Slow
        ms = a['ms'] * MS_STEP * (SLOW if (a['kind'] == K_VSTOP and self.slow) else 1.0)
        rel = ticks(ms * (1.0 if self.speed > 114 else self.speed_factor(False)))
        gone = frame_copy(silent)
        if a['kind'] == K_VSTOP:
            gone = {'f': [tgt['f'][0], tgt['f'][1], tgt['f'][2], 0.0, 0.0],
                    'a': [tgt['a'][0], tgt['a'][1] * BAR_UP, tgt['a'][2] * BAR_UP, 0.0, 0.0],
                    'lv': tgt['lv'] * 10 ** (a['bl'] / 40.0), 'nf': 0.0, 'nw': 0.0, 'na': 0.0}
            if 46 <= i <= 49:
                gone['a'][1], gone['a'][2] = tgt['a'][1] * ABAR_UP, tgt['a'][2] * ABAR_UP
                gone['nf'], gone['nw'], gone['na'] = BAR_NF, BAR_NW, BAR_NA
            if i in (42, 43):
                gone['a'][1] = gone['a'][2] = 0.0
                gone['nf'], gone['nw'], gone['na'] = LBAR_NF, LBAR_NW, LBAR_NA
        bar = frm if not (a['kind'] == K_VSTOP and not voiced_from) else gone
        clms = a['cl'] if a['cl'] else CLOSURE
        if a['kind'] == K_VSTOP and not voiced_from and nxt is not None and not self.slow_next and not self.slow and clms > 30.0:
            clms = 30.0                                                     # rule 1
        if voiced_from and clms < JOIN_CLOSURE:
            clms = JOIN_CLOSURE
        if a['kind'] == K_VSTOP and voiced_from and i == 47:
            clms += 13.0                                                    # rule 2
        if a['kind'] == K_STOP and self.after_pause:
            clms += 15.0                                                    # rule 3
        last_nasal = 140 <= self.prev_code <= 144
        if i in (66, 67) and last_nasal and voiced_from:
            clms += 15.0                                                    # rule 4
        if a['kind'] == K_STOP and self.slow and voiced_from and (nxt is None or i != 63):
            clms += 20.0                                                    # rule 5
        nasal_join = a['kind'] == K_VSTOP and last_nasal and voiced_from
        if nasal_join:
            clms = NASAL_CLOSURE
            if i in (46, 47, 50, 51) and not self.slow:
                clms += 10.0                                                # rule 6
            if self.prev_code == 143:
                clms += 40.0                                                # rule 7
            if self.slow:
                clms *= SLOW
        closure = ticks(clms * self.speed_factor(False))
        segs = []

        def seg(n, fa, fb, v):
            if n > 0:
                segs.append({'ticks': n, 'voiced': 1 if v else 0, 'gate': 0, 'flags': 0, 'pa': 0, 'pb': 0, 'lr': 0,
                             'from': frame_copy(fa), 'to': frame_copy(fb)})
        if i == 43 and not voiced_from:                                     # BO from silence: an event before its bar
            ev = frame_copy(gone)
            ev['a'][0] = gone['a'][0] * BO_PRE_F1
            seg(ticks(BO_PRE), ev, ev, True)
            seg(ticks(BO_PRE_GAP), silent, silent, False)
        if nasal_join:
            quiet = frame_copy(gone)
            quiet['lv'] = gone['lv'] * NASAL_BAR
            quiet['a'][0] *= 0.3
            quiet['a'][1] *= 2.5
            quiet['a'][2] *= 2.5
            quiet['f'][1] = bar['f'][1] * 0.92
            quiet['f'][2] = bar['f'][2] * 0.82
            fade = int(closure * NASAL_FADE)
            seg(fade, bar, quiet, True)
            seg(closure - fade, quiet, quiet, True)
        elif a['kind'] == K_STOP and sum(bar['a'][:3]) + bar['na'] > 0 and closure > ticks(10.0) + 1:
            seg(ticks(10.0), bar, gone, sum(bar['a'][:3]) > 0)
            seg(closure - ticks(10.0), gone, gone, False)
        else:
            seg(closure, bar, gone, a['kind'] == K_VSTOP or sum(bar['a'][:3]) > 0)
        nasal_ramp = False
        if nasal_join and rel > ticks(NASAL_RAMP) + 1:
            low = frame_copy(tgt)
            low['lv'] = tgt['lv'] * NASAL_RAMP_FROM
            seg(ticks(NASAL_RAMP), low, tgt, True)
            seg(rel - ticks(NASAL_RAMP), tgt, t2, True)
            nasal_ramp = True
        else:
            seg(rel, tgt, t2, a['kind'] == K_VSTOP)
        prm['onset'] = 0 if nasal_ramp else ticks(a['ob'])
        prm['onset_from'] = sum(g['ticks'] for g in segs[:-1])
        prm['release_gain'] = 10 ** (a['rl'] / 40.0) if a['rl'] and prm['onset_from'] > 0 else 1.0
        if a['kind'] == K_VSTOP and not voiced_from:
            prm['attack'] = ticks(FRIC_RAMP)
        if prm['onset'] > 0:
            prm['attack'] = 0
        if a['kind'] == K_VSTOP and a['ba'] and not voiced_from:
            prm['attack'] = ticks(a['ba'])
        return segs

    def first_frame(self, code):
        """The frame a sound starts on (a glide's: its first allophone's)."""
        return self.plans[str(code)]['plan']['segments'][0]['to']

    def prepare(self, code, nxt, copy=False):
        """The sound's segments and parameters, from its plan, for the controls and the sounds around it."""
        s = self.plans[str(code)]
        effect = code >= 200
        kind = s.get('kind', -1)
        idx = code - 128
        # the plan for the context: consonants and nasals have their own after a pause, after a voiced sound and after
        # an unvoiced one; vowels, glides and liquids start from the solo plan and are joined at run time
        p = s['plan']
        ctx = None
        if copy:
            p = s['copy']
        elif not effect and kind not in (K_VOWEL, K_GLIDE) and idx not in LIQUIDS:
            if self.after_pause:
                ctx = 'after_pause'
            elif self.joined and self.last is not None:
                ctx = 'after_voiced' if self.last_voiced else 'after_unvoiced'
            if ctx:
                p = self.plans['%s_%d' % (ctx, code)]['plan']
        segs = []
        lf = self.speed_factor(True) / self.speed_factor_at_fx(114) if effect else self.length_factor(kind)
        bh = self.bend_hz()
        plan_ticks = [g['ticks'] for g in p['segments']]
        T0 = sum(plan_ticks)
        T1 = max(1, int(T0 * lf + 0.5))
        # rule 8: a vowel or glide above Pitch 88 runs longer, 16 % at 150, linear in Pitch
        if not effect and kind in (K_VOWEL, K_GLIDE) and self.pitch > 88:
            T1 = int(T1 * (1.0 + 0.16 * (self.pitch - 88) / 62.0) + 0.5)
        new = [max(1, int(t * lf + 0.5)) for t in plan_ticks]
        if not effect and not copy and ctx is None and len(plan_ticks) >= 2 and T1 != T0:
            new = [max(1, int(t * T1 / T0 + 0.5)) for t in plan_ticks]
            tr0 = plan_ticks[0]
            if kind == K_GLIDE and len(plan_ticks) == 4:
                # the glide holds its first frame for a share of the sound (the transition inside it) and moves over another
                h = (plan_ticks[0] + plan_ticks[1]) / T0
                m = plan_ticks[2] / T0
                hold, move = int(T1 * h + 0.5), int(T1 * m + 0.5)
                new = [min(tr0, hold - 1), hold - min(tr0, hold - 1), move, T1 - hold - move]
            elif kind != K_VOWEL and len(plan_ticks) == 2:
                # the common transition (25 ms) doesn't change with Speed
                new = [min(tr0, T1 - 1), T1 - min(tr0, T1 - 1)]
        for g, nt in zip(p['segments'], new):
            g = dict(g)
            g['from'] = frame_copy(g['from'])
            g['to'] = frame_copy(g['to'])
            g['ticks'] = max(1, nt)
            if not effect and bh:
                for fr in (g['from'], g['to']):
                    for k in range(3):
                        if fr['f'][k] > 0:
                            fr['f'][k] += bh
            segs.append(g)
        prm = dict(p)
        if not effect and not copy and kind in (K_STOP, K_VSTOP):
            prm = dict(s['plan'])
            segs = self.build_stop(code, nxt, prm)
            ctx = 'stop'
        # joined to the sound before: it starts from where the voice is, without its attack
        if self.joined and not effect:
            prm['attack'] = 0
            prm['pon'] = 0
            if self.last is not None and sum(self.last['a'][:3]) > 0 and segs and ctx is None:
                f0 = segs[0]['from']
                for k in range(3):
                    f0['f'][k] = self.last['f'][k]
                    f0['a'][k] = self.last['a'][k]
                f0['lv'] = self.last['lv']
        # a vowel moves at a rate: 5 ms per ERB of F1 or F2 distance from where the voice is (none from silence), never
        # under the common 25 ms, stretched by Speed and Slow
        if kind == K_VOWEL and not copy and len(segs) == 2 and not effect:
            f0, tgt = segs[0]['from'], segs[0]['to']
            de = 0.0
            if self.joined and self.last is not None and sum(self.last['a'][:3]) > 0:
                de = max(abs(erb(f0['f'][q]) - erb(tgt['f'][q])) for q in range(2))
            ms = max(5.0 * de, TRANSITION)
            tr = ticks(ms * self.speed_factor(False) * (SLOW if self.slow else 1.0))
            tot = segs[0]['ticks'] + segs[1]['ticks']
            tr = min(tr, tot - 1)
            segs[0]['ticks'], segs[1]['ticks'] = tr, tot - tr
        # followed at once by another sound: no release, and the next one's start covers this one's end
        self.joined = False
        if nxt is not None and not effect and segs:
            kc = kind
            nk = self.plans[str(nxt)].get('kind', -1) if nxt <= 199 else -1
            both = segs[-1]['voiced'] and kc not in (K_STOP, K_VSTOP) and nxt <= 199 and nk not in (K_FRIC, K_STOP)
            cut = 0 if (nxt == code or kc == K_STOP) else ticks(OVERLAP_V if both else OVERLAP)
            # rule 15: no overlap into TT (but from a nasal, or with a Slow on the TT)
            if nxt == 191 and not (140 <= code <= 144) and not self.slow_next:
                cut = 0
            # rule 17: a nasal (MM NE NO NGE NGO) and a vowel join with a short overlap: 13 ms into the vowel (MM 22),
            # 15 ms from a vowel into the nasal
            if both and nxt <= 199:
                sf = self.speed_factor(False) * (SLOW if self.slow else 1.0)
                if 140 <= code <= 144 and nk == K_VOWEL:
                    cut = ticks((13.0 + (9.0 if code == 140 else 0.0)) * sf)
                elif 140 <= nxt <= 144 and kc == K_VOWEL:
                    cut = ticks(15.0 * sf)
            # a vowel, glide or WW RR into a vowel, glide or WW RR (rule 33: LE and LO join as the nasals do): cut JOIN_A - JOIN_K d ms (d the ERB distance of
            # F1 (x0.6) and F2 from this sound's last frame to the next one's first), plus the sounds' own terms; below
            # zero it runs on
            vg = lambda k, i: k in (K_VOWEL, K_GLIDE) or i in (19, 20)
            crossing = False
            if both and nxt != code and vg(kc, idx) and nxt <= 199 and vg(nk, nxt - 128):
                a = segs[-1]['to']['f']
                b = self.first_frame(nxt)['f']
                d = sum((JOIN_W1 if q == 0 else 1.0) * abs(erb(a[q]) - erb(b[q] + (self.bend_hz() if b[q] > 0 else 0))) for q in range(2))
                ms = (JOIN_A - JOIN_K * d + ALLOJ.get(idx, 0) + (0 if idx in (19, 20) else ALLOJ.get(nxt - 128, 0))) * self.speed_factor(False)
                if ms >= 0:
                    cut = ticks(ms)
                    crossing = True
                else:
                    cut = 0
                    segs[-1]['ticks'] += ticks(-ms)
            # rule 18: a voiced stop into a vowel or glide, no Slow on it: 30 - 10 d ms more off its end (d the ERB
            # distance of its release's F2 to the vowel's); below zero its release runs on (not after BO)
            if kc == K_VSTOP and code not in (178, 179) and nxt != code and nk in (K_VOWEL, K_GLIDE):
                d = abs(erb(segs[-1]['to']['f'][1]) - erb(self.first_frame(nxt)['f'][1] + (self.bend_hz() if self.first_frame(nxt)['f'][1] > 0 else 0)))
                extra = 30.0 - 10.0 * d
                if extra > 0.0:
                    cut += ticks(extra * self.speed_factor(False))
                elif code != 171:
                    segs[-1]['ticks'] += ticks(-extra * self.speed_factor(False))
            if cut > 0 and segs[-1]['ticks'] > cut + 1:
                segs[-1]['ticks'] -= cut
            elif crossing and cut > 0 and len(segs) > 1 and sum(g['ticks'] for g in segs) > cut + ticks(20.0):
                # a crossing cut longer than the last segment trims across the segments (an overlap is skipped)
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
        return segs, prm, effect

    def speed_factor_at_fx(self, sp):
        return (FX_SPEED_A - sp) / FX_SPEED_B

    # ------------------------------------------------------------ one sound
    def play(self, segs, prm, effect, code=0):
        if self.trace:
            print('%d %d total %d attack %d release %d:' % (len(self.out), code, sum(g['ticks'] for g in segs), prm['attack'],
                  prm['release']), ' '.join('%d%s' % (g['ticks'], 'v' if g['voiced'] else '') for g in segs))
        self.effect = effect
        self.seg = segs
        self.cur = self.tick = self.stick = 0
        self.stotal = sum(g['ticks'] for g in segs)
        self.attack, self.release = int(prm['attack']), int(prm['release'])
        self.onset, self.onset_from, self.onset_gain = int(prm['onset']), int(prm['onset_from']), prm['onset_gain']
        self.release_gain, self.attack_from, self.pon = prm['release_gain'], int(prm['attack_from']), prm['pon']
        self.wfloor, self.thump, self.thk, self.nhk = prm['wfloor'], prm['thump'], prm['thk'], prm['nhk']
        self.ndk = prm['ndk']
        self.lpa, self.lpr, self.lpc, self.lps = prm['lpa'], prm['lpr'], prm['lpc'], prm['lps']
        self.lpcr, self.lpsr, self.lpt = prm['lpcr'], prm['lpsr'], int(prm['lpt'])
        self.fxburst, self.fxbk, self.fxbms, self.fxhpk = prm['fxburst'], prm['fxbk'], prm['fxbms'], prm['fxhpk']
        self.bscale, self.wobr, self.wobd = prm['bscale'], prm['wobr'], prm['wobd']
        self.aplain, self.vafter = prm['aplain'], prm['vafter']
        self.neq, self.eqc = int(prm['neq']), prm['eq']
        self.thlp = self.fxblp = 0.0
        self.wobph = 0.0
        self.bedk = 0.0
        PON_FLOOR = 0.25
        self.PON_FLOOR = PON_FLOOR
        while self.cur < len(self.seg):
            self.out.append(self.tick_one())

    def tick_one(self):
        s = self.seg[self.cur]
        t = self.tick / (s['ticks'] - 1) if s['ticks'] > 1 else 1.0
        fl = s['flags']
        f = {'f': [0.0] * NTONE, 'a': [0.0] * NTONE}
        for k in range(NTONE):
            fa, fb = s['from']['f'][k], s['to']['f'][k]
            if (fl & FX_EXP) and fa > 0 and fb > 0:
                f['f'][k] = fa * math.exp(t * math.log(fb / fa))
            elif fl & FX_EXPDECAY:
                f['f'][k] = fb + (fa - fb) * math.exp(-4.0 * t)
            else:
                f['f'][k] = lerp(fa, fb, t)
            f['a'][k] = lerp(s['from']['a'][k], s['to']['a'][k], t)
        lv = lerp(s['from']['lv'], s['to']['lv'], t)
        lrg = 1.0
        if s['lr'] != 0.0:
            lrg = math.exp(s['lr'] * t * (0.5 * math.log(10) / 20.0))
            lv *= lrg
        nf = lerp(s['from']['nf'], s['to']['nf'], t)
        nw = lerp(s['from']['nw'], s['to']['nw'], t)
        na = lerp(s['from']['na'], s['to']['na'], t)
        if fl & FX_SMOOTH:
            if self.stick == 0:
                self.xa = list(f['a'])
            for k in range(NTONE):
                onoff = f['a'][k] < 0.5 or self.xa[k] < 0.5 or (self.xa[k] < f['a'][k] * 0.5 and self.xa[k] < 2.0)
                self.xa[k] = self.xa[k] + (f['a'][k] - self.xa[k]) / 24.0 if onoff else f['a'][k]
                f['a'][k] = self.xa[k]
        else:
            self.xa = list(f['a'])
        if self.effect:
            if not self.fslon:
                self.fsl = list(f['f'])
                self.ftg = list(f['f'])
                self.fsn = [0] * NTONE
                self.fslon = 1
            vz = 1 if fl & (FX_VOICED | FX_PULSED) else 0
            plain = not vz and not self.fsv
            self.fsv = vz
            for k in range(NTONE):
                tg = f['f'][k]
                was = self.fsa[k] > 0.0
                self.fsa[k] = f['a'][k]
                if f['a'][k] <= 0.0 or not was:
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
                f['f'][k] = self.fsl[k]
        else:
            self.fslon = 0
        self.last = {'f': list(f['f']), 'a': list(f['a']), 'lv': lv, 'nf': nf, 'nw': nw, 'na': na}

        v = 0.0
        want = 1.0 if s['voiced'] and self.pitch > 0 else 0.0
        if not (fl & FX_SMOOTH) or self.stick == 0:
            self.xv = want
        else:
            self.xv += (want - self.xv) / 24.0 if want > self.xv else want - self.xv
        if s['voiced'] and self.pitch > 0:
            if self.ptick <= 0:
                rate = self.pitch + s['pa'] + ((s['pb'] - s['pa']) * self.tick / (s['ticks'] - 1) if s['ticks'] > 1 else s['pb'] - s['pa'])
                rate = max(rate, 10.0)
                step = int(rate * 65536.0 / 8000.0)
                if fl & (FX_VOICED | FX_PULSED):
                    self.period = int(math.ceil(8000.0 / rate))
                    if rate == int(rate) and int(rate) in (44, 51, 53, 56, 63, 77, 87, 88, 92, 104, 127, 151):
                        self.period += 1
                else:
                    self.period = 65536 // step + 1
                self.ptick = self.period
                if not self.vstarted:
                    self.vcount = 0
                if not self.effect and self.aplain and not self.vafter:
                    self.vcount += 1
                    if self.vcount == 3:
                        self.ptick += 12
                self.vstarted = True
            nfm = 3 if (not (fl & FX_VOICED) or (fl & FX_ALL)) else (1 if fl & FX_ONE else 2)
            if self.ptick == self.period and not (fl & FX_PULSED):
                for k in range(nfm):
                    self.phase[k] = 0.0
            age = self.period - self.ptick
            x = age / self.period
            sh = fl & FX_SHAPE
            if sh == FX_SINE:
                env = 0.5 + 0.5 * sin2pi(x + 0.25)
            elif sh == FX_TRI:
                env = x
            elif sh == FX_SQUARE:
                env = 1.0 if x < 0.5 else 0.0
            else:
                env = age / ENV_RISE if age < ENV_RISE else 1.0 - (age - ENV_RISE) / ENV_FALL
                env = max(env, 0.0)
            sm = 0.0
            for k in range(nfm):
                sm += f['a'][k] * sin2pi(self.phase[k])
                self.phase[k] += f['f'][k] / NOMINAL
            v -= self.xv * env * sm / 128.0 * lv * (0.6 if fl & FX_PULSED else 1.0)
            self.venv = env
            for k in range(nfm, NTONE):
                if k >= 3 and f['a'][k] <= 0.0 and f['f'][k] <= 0.0:
                    continue
                v += f['a'][k] / 128.0 * 0.6 * lv * sin2pi(self.phase[k])
                self.phase[k] += f['f'][k] / NOMINAL
            if self.effect and self.wobd > 0.0:
                v *= 1.0 + self.wobd * sin2pi(self.wobph)
                self.wobph += self.wobr / RATE
                if self.wobph >= 1.0:
                    self.wobph -= 1.0
            self.ptick -= 1
        else:
            self.ptick = 0
            self.vstarted = False
            self.vcount = 0
            self.venv = 1.0
            self.wander += (WANDER_DEPTH / (0.57735 * math.sqrt(WANDER_RATE / 2.0)) * self.rj() - self.wander) * WANDER_RATE
            self.am += (AM_DEPTH / (0.57735 * math.sqrt(AM_RATE / 2.0)) * self.rj() - self.am) * AM_RATE
            for k in range(NTONE):
                if f['f'][k] > 0.0 and f['a'][k] > 0.0:
                    v += f['a'][k] / 128.0 * 0.6 * lv * sin2pi(self.phase[k])
                self.phase[k] += f['f'][k] * (1.0 + (self.wander if fl & FX_WANDER else 0.0)) / NOMINAL
            v *= 1.0 + self.am * (1.0 if fl & FX_WANDER else AM_STEADY / AM_DEPTH)
            if self.effect and self.wobd > 0.0:
                v *= 1.0 + self.wobd * sin2pi(self.wobph)
                self.wobph += self.wobr / RATE
                if self.wobph >= 1.0:
                    self.wobph -= 1.0

        if na > 0.0:
            nfc, lvl = nf, 1.0
            if (fl & FX_NSWEEP) and s['gate'] > 0:
                p = (self.tick % s['gate']) / s['gate']
                sw = p / 0.5 if p < 0.5 else 1.0 - (p - 0.5) / 0.5
                nfc *= 0.5 + 1.35 * sw
                lvl = math.exp(-5.0 * sw / 20.0 * math.log(10))
            r = math.exp(-math.pi * max(nw, 10.0) / RATE)
            c = sin2pi(nfc / RATE + 0.25)
            r2 = r * r
            g = math.sqrt(max(0.0, (1.0 - r2) * ((1.0 + r2) ** 2 - 4.0 * r2 * c * c) / (1.0 + r2)))
            ex = self.r()
            if fl & FX_BUZZ:
                vper = int(8000.0 / self.pitch) + 1 if self.pitch > 0 else 92
                if self.bzclk <= 0:
                    self.bzclk = vper
                ex = math.sqrt(vper / 12.0) if self.bzclk == vper else 0.0
                self.bzclk -= 1
                rate = self.pitch + s['pa'] + ((s['pb'] - s['pa']) * self.tick / (s['ticks'] - 1) if s['ticks'] > 1 else s['pb'] - s['pa'])
                rate = max(rate, 10.0)
                per = min(int(math.ceil(8000.0 / rate)), 1023)
                old = self.bzbuf[(self.bzpos - per) & 1023]
                self.bzbuf[self.bzpos & 1023] = ex
                self.bzpos += 1
                ex = (ex - 0.6 * old) * 0.8574929257125441 * 0.25
            y = g * ex + 2.0 * r * c * self.nz[0] - r2 * self.nz[1]
            self.nz[1] = self.nz[0]
            self.nz[0] = y
            if self.effect and (fl & FX_WANDER):
                y2 = g * y + 2.0 * r * c * self.nz2[0] - r2 * self.nz2[1]
                self.nz2[1] = self.nz2[0]
                self.nz2[0] = y2
                y = y2
            if fl & FX_ALL:
                lvl *= self.venv
            yo = y
            if not self.effect or (fl & FX_NSWEEP) or self.fxhpk > 0.0:
                k = (self.fxhpk if self.fxhpk > 0.0 else NSWEEP_HPK) if self.effect else self.nhk
                o1 = k * (self.nhp[1] + y - self.nhp[0])
                self.nhp[0] = y
                self.nhp[1] = o1
                o2 = k * (self.nhp[3] + o1 - self.nhp[2])
                self.nhp[2] = o1
                self.nhp[3] = o2
                band = o2
                if self.ndk > 0.0 and self.cur == len(self.seg) - 1 and s['ticks'] > 1:
                    band *= math.exp(math.log(self.ndk) * self.tick / (s['ticks'] - 1))
                yo = band + self.wfloor * ex
            if self.thump > 0.0 and self.stick < ticks(THUMP_MS):
                self.thlp += self.thk * (ex - self.thlp)
                yo += self.thump * self.thlp * (1.0 - self.stick / ticks(THUMP_MS))
            v += lvl * lv * na / 128.0 * 0.86 * yo
            if fl & FX_BUZZ:
                self.vbuzz = lvl * lv * na / 128.0 * 0.86 * y

        if s['gate'] > 0 and not (fl & FX_NSWEEP) and self.tick % s['gate'] >= (s['gate'] * 69) // 100:
            v *= 0.02
        fg = lrg
        if fl & FX_DECAY:
            fg *= math.exp(-DECAY_DB * t / 20.0 * math.log(10))
        if fl & FX_FADE:
            fg *= 1.0 - t
        v *= fg / lrg
        if fl & FX_BUMP:
            v *= sin2pi(0.5 * t)

        att, rel = self.attack, self.release
        if self.stick < att:
            v *= self.PON_FLOOR + (1.0 - self.PON_FLOOR) * self.stick / att if self.pon else self.stick / att
        if self.attack_from > 0 and self.stick >= self.attack_from and self.stick - self.attack_from < att:
            v *= (self.stick - self.attack_from) / att
        if self.stotal - self.stick < rel:
            v *= (self.stotal - self.stick) / rel
            fg *= (self.stotal - self.stick) / rel
        self.bedk = math.sqrt(1.0) / (fg if fg > 0.1 else 0.1)
        if self.onset_from <= self.stick < self.onset_from + self.onset:
            v *= self.onset_gain
        if self.onset_from > 0 and self.stick >= self.onset_from:
            v *= self.release_gain
        if self.fxburst > 0.0 and self.stick < ticks(self.fxbms):
            self.fxblp += self.fxbk * (2.0 * self.r() - self.fxblp)
            v += self.fxburst * self.fxblp * (1.0 - self.stick / ticks(self.fxbms))
        if self.lpa > 0.0 and self.stick >= self.lpt:
            v += self.lpa * self.lps * (1.0 - math.exp(-(self.stick - self.lpt) / (LP_RISE * RATE / 1000.0)))
            c = self.lpc * self.lpcr - self.lps * self.lpsr
            self.lps = (self.lps * self.lpcr + self.lpc * self.lpsr) * self.lpr
            self.lpc = c * self.lpr
        self.stick += 1

        for k in range(self.neq):
            c = self.eqc[k]
            y = c[0] * v + self.eqz[k][0]
            self.eqz[k][0] = c[1] * v - c[3] * y + self.eqz[k][1]
            self.eqz[k][1] = c[2] * v - c[4] * y
            v = y
        self.vbed = bool((fl & FX_VOICED) and not (fl & (FX_ALL | FX_SMOOTH)))
        v = self.output_stage(v, s['voiced'] and not (fl & (FX_VOICED | FX_PULSED)))
        k = math.exp(-2.0 * math.pi * FX_OUT_HP / RATE)
        self.fxhpz = k * self.fxhpz + (1.0 - k) * v
        v -= self.fxhpz

        self.tick += 1
        if self.tick >= s['ticks']:
            self.tick = 0
            self.cur += 1
        return v

    def output_stage(self, v, voice):
        v *= self.volume_gain()
        if self.effect:
            v += FX_DIST2 * v * v
        r = self.r()
        if voice:
            self.bedhold = abs(v) if abs(v) > self.bedhold else self.bedhold * 0.993770
            v += 0.024 * 2.0 * r * self.bedhold
        elif self.effect:
            self.bed += FX_BED_POLE * (v - self.vbuzz - self.vprev - self.bed)
            v += FX_SLEW * self.bscale * 2.0 * r * self.bed * (self.bedk if self.bedk > 0.0 else 1.0)
            self.bedk = 0.0
            self.bedhold = abs(v) if abs(v) > self.bedhold else self.bedhold * 0.993770
            v += (0.048 if self.vbed else 0.024) * 2.0 * r * self.bedhold
        else:
            self.bed += BED_POLE * (v - self.vbuzz - self.vprev - self.bed)
            v += SLEW * self.bscale * 2.0 * r * self.bed
        self.lastr = r
        self.vprev = v - self.vbuzz
        self.vbuzz = 0.0
        return v

    def silence(self, n):
        """Idle ticks: the voice has stopped; the output's high pass rings down."""
        self.last = None
        self.joined = False
        for _ in range(n):
            self.fxhpz *= math.exp(-2.0 * math.pi * FX_OUT_HP / RATE)
            self.out.append(-self.fxhpz)
        self.ptick = 0
        self.vstarted = False
        self.vcount = 0
        self.nz = [0.0, 0.0]
        self.nhp = [0.0] * 4

    # ------------------------------------------------------------ the code stream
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
                    self.pause_ms(10.0 * x)
                continue
            i += 1
            if c <= 6:
                f = self.speed_step() if self.speed > 115 else (FX_SPEED_A - self.speed) / FX_SPEED_B
                self.pause_ms(PAUSE_MS[c] * f)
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
                copies = max(repeat, 1) if c <= 199 else 1      # an effect ignores Repeat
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
        self.silence(ticks(100))

    def pause_ms(self, ms):
        self.joined = False
        self.after_pause = self.had_sound
        self.silence(ticks(ms))


def atarivox_output(chip):
    """The chip's samples held, through the AtariVox's low pass (two real poles and a zero), at 48 kHz: the
    reference's SJ_OUTPUT_ATARIVOX."""
    w = 2.0 * math.pi * LPF_FC / RATE
    h = 0.5 / min(LPF_Q, 0.499)
    rr = math.sqrt(h * h - 1.0)
    l0, l1 = w * (h - rr), w * (h + rr)
    l4 = l1 / (l1 - l0)
    l5 = l1 / (2.0 * math.pi * LPF_ZERO / RATE)
    step = RATE / OUT_RATE
    e2s, e3s = math.exp(-l0 * step), math.exp(-l1 * step)
    z0 = z1 = 0.0
    held, heldpos = 0.0, 0.0
    out = []
    it = iter(chip)

    def settle(x, e1, e2):
        nonlocal z0, z1
        u1 = z0 - x
        z0 = x + u1 * e1
        z1 = x + (z1 - x) * e2 + u1 * l4 * (e1 - e2)
    n = int(len(chip) / step)
    for _ in range(n):
        if heldpos + step < 1.0:
            settle(held, e2s, e3s)
            heldpos += step
        else:
            a = 1.0 - heldpos
            b = step - a
            settle(held, math.exp(-l0 * a), math.exp(-l1 * a))
            held = next(it, 0.0)
            settle(held, math.exp(-l0 * b), math.exp(-l1 * b))
            heldpos = b
        out.append(z1 + l5 * (z0 - z1))
    return out


def main():
    trace = sys.argv[1] == '--trace'
    if trace:
        del sys.argv[1]
    out = sys.argv[1]
    codes = [int(x.rstrip(','), 0) for x in sys.argv[2:] if x.rstrip(',')]
    p = Port(load_plans())
    p.trace = trace
    p.run(codes)
    y = atarivox_output(p.out)
    with wave.open(out, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(OUT_RATE)
        w.writeframes(struct.pack('<%dh' % len(y), *(max(-32767, min(32767, int(v * 32767))) for v in y)))


if __name__ == '__main__':
    main()
