#!/usr/bin/env python3
"""The port's data ROM (docs/ATARIVOX.md, "The port"): 20-bit words, built
from the reference's plans (sj_plans.json) and allophone table, and the
tables the engine's arithmetic reads (sjfx.py). build() returns the ROM as a
list and a dict of symbols; sjfx.py's planner and synthesizer read the same
list, so the engine's program, which reads the ROM, can match them.

Layout (addresses in the symbols):
  tables      SIN (512, Q12 signed), ENV (64, Q12), RECIP (1024, 2^19/n),
              R_TAB, RECIP1P (256 each, Q16), SQRT (1024, Q16), VPERIOD (256),
              VOL (128, Q12), SF_SPEECH, SF_FX, SF_STEP, SF_LOW (128 each,
              Q16 length factors by Speed), ERB (257, Q12 of ERB on 16 Hz
              steps), DB40 (110, Q16 of 10^((i - 64) / 40): -64 to +45), BEND (16, Hz), PITCHF (256, Q16:
              rule 8's length by Pitch), ALLOJ (72, ms: the join terms)
  ALLO        72 x 24 words: the fields of the reference's allophone table
              the run-time rules read (A_* offsets)
  ALLOG       72 x 3: a voiced stop's release formants (16 Hz steps; 0: none)
  FRAMES      a frame: f0 f1 f2 a0 a1 a2 (1/4 Hz, 1/64), lv (Q16), nf, nw
              (Hz), na (1/64); an effect's frames 4 words more: f3 f4 a3 a4
  PARAMS      a parameter block: a mask of the 26 parameters that are not 0
              (bits 0-15, then 16-25), then their values in order
  PLANS       a plan: [segment count, parameter block], then per segment
              [ticks, flags | 0x10000 if extras | 0x20000 if voiced, from frame,
              to frame] and,
              with extras, [gate, pa (Q8, signed), pb (Q8), lr (Q8)]
  INDEX       PLAN_INDEX + 4 x (code - 128): the plan of each sound alone,
              after a pause, after a voiced sound, after an unvoiced one (0:
              none, the solo one); COPY_INDEX + (code - 128): its Repeat copy

MIT licence, as the rest of the Pocket port's own code.
"""
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sjport as P                                          # noqa: E402

ROM_WORDS = 20480
M20 = 0xFFFFF
A_FIELDS = ('kind ms f1 f2 f3 a1 a2 a3 nf nw na cp lv cb ob og cl rl ba bl aa gh gm').split()
A = {k: i for i, k in enumerate(A_FIELDS)}
A_WORDS = 24
PARAM_KEYS = ('attack release onset onset_from onset_gain release_gain attack_from pon wfloor thump thk nhk ndk bscale '
              'lpa lpr lpc lps lpcr lpsr lpt fxburst fxbk fxbms fxhpk aplain vafter').split()
PK = {k: i for i, k in enumerate(PARAM_KEYS)}
# how each parameter is held: ticks and flags as they are, gains Q12, the rest Q16 (ndk as its natural log)
Q12_KEYS = ('onset_gain', 'release_gain')
INT_KEYS = ('attack', 'release', 'onset', 'onset_from', 'attack_from', 'pon', 'lpt', 'aplain', 'vafter')
CONTEXTS = ('plan', 'after_pause', 'after_voiced', 'after_unvoiced')


def q(x, n):
    return int(round(x * (1 << n)))


def w20(x):
    assert -(1 << 19) <= x < (1 << 20), x
    return x & M20


def quant_frame(fr):
    """(f0 f1 f2 a0 a1 a2 lv nf nw na, f3 f4 a3 a4): the speech's ten words, then the effects' four."""
    f = [round(x * 4) for x in fr['f']]
    a = [round(x * 64) for x in fr['a']]
    return tuple(f[:3] + a[:3] + [round(fr['lv'] * 65536), round(fr['nf']), round(fr['nw']), round(fr['na'] * 64)] +
                 f[3:] + a[3:])


def sparse(block):
    mask = sum(1 << i for i, v in enumerate(block) if v)
    return [mask & 0xFFFF, mask >> 16] + [v for v in block if v]


def param_block(p):
    out = []
    for k in PARAM_KEYS:
        v = p[k]
        if k in INT_KEYS:
            out.append(int(v))
        elif k in Q12_KEYS:
            out.append(q(v, 12))
        elif k == 'ndk':
            out.append(q(math.log(v), 16) if v > 0 else 0)
        elif k == 'fxbms':
            out.append(P.ticks(v))
        else:
            out.append(q(v, 16))
    return tuple(out)


def build():
    plans_json = P.load_plans()
    allo, allog = P.load_tables()
    rom = [0] * ROM_WORDS
    sym = {}
    at = [0]

    def put(name, values):
        sym[name] = at[0]
        for v in values:
            rom[at[0]] = w20(v)
            at[0] += 1
        return sym[name]

    rate = P.RATE
    put('SIN', [int(round(4095 * math.sin(2 * math.pi * i / 1024))) for i in range(512)])
    put('ENV', [0] + [int(round(4096 * max(0.0, 1.0 - (age - P.ENV_RISE) / P.ENV_FALL))) for age in range(1, 64)])
    put('RECIP', [(1 << 19) - 1] + [int(round((1 << 19) / n)) for n in range(1, 1024)])
    put('R_TAB', [int(round(65536 * math.exp(-math.pi * max(16 * i, 10) / rate))) for i in range(256)])
    put('RECIP1P', [int(round(65536 / (1.0 + i / 256.0))) for i in range(256)])
    put('SQRT', [int(round(65536 * math.sqrt(i / 256.0))) for i in range(1024)])
    put('VPERIOD', [0] * 10 + [65536 // int(r * 65536.0 / 8000.0) + 1 for r in range(10, 256)])
    vol = []
    for v in range(128):
        pp = P.Port.__new__(P.Port)
        pp.volume = v
        vol.append(q(P.Port.volume_gain(pp), 12))
    put('VOL', vol)
    put('SF_SPEECH', [q((P.SPEED_A - s) / P.SPEED_B, 16) for s in range(128)])
    put('SF_FX', [q((P.FX_SPEED_A - s) / P.FX_SPEED_B, 16) for s in range(128)])
    put('SF_STEP', [q((155.9 - s) / 47.4, 16) for s in range(128)])
    put('SF_LOW', [q((149.3 - s) / 35.3, 16) for s in range(128)])
    put('ERB', [q(21.4 * math.log10(1.0 + 0.00437 * 16 * i), 12) for i in range(257)])
    put('DB40', [q(10 ** ((i - 64) / 40.0), 16) for i in range(110)])
    put('BEND', [int(P.BEND_HZ * (b - 5) + (P.BEND_HZ / 2 if b < 5 else 0)) for b in range(16)])
    put('PITCHF', [q(1.0 + 0.16 * (p - 88) / 62.0, 16) if p > 88 else 65536 for p in range(256)])
    put('ALLOJ', [P.ALLOJ.get(i, 0) for i in range(72)])
    put('PAUSE', P.PAUSE_MS)
    # an effect's pulse at a whole rate in this list runs a tick longer (sjfx.py)
    perx = (44, 51, 53, 56, 63, 77, 87, 88, 92, 104, 127, 151)
    put('PERX', [1 if r in perx else 0 for r in range(256)])
    # the swept noise band (FX_NSWEEP): its centre (Q16 of the start's) and level (Q16) at 33 points of the sweep
    put('SWF', [q(0.5 + 1.35 * i / 32.0, 16) for i in range(33)])
    put('SWL', [q(math.exp(-5.0 * (i / 32.0) / 20.0 * math.log(10)), 16) for i in range(33)])
    # "Ready" (SCP V): RR EH ED IY at a flat Pitch 69, the Pitch put back after
    put('READY', [22, 69, 148, 131, 176, 128, 0x100])

    # the allophone table
    rows = []
    for i, a in enumerate(allo):
        row = [a[k] for k in A_FIELDS]
        rows += row + [0] * (A_WORDS - len(row))
    put('ALLO', rows)
    g = []
    for i in range(72):
        g += list(allog.get(i, (0, 0, 0)))
    put('ALLOG', g)

    # plans: which ones the engine keeps (the context plans only for the sounds that use them)
    plans = {}
    for code in range(128, 255):
        s = plans_json[str(code)]
        plans[('plan', code)] = s['plan']
        if 'copy' in s:
            plans[('copy', code)] = s['copy']
        if code <= 199:
            kind = allo[code - 128]['kind']
            if kind in (P.K_NASAL, P.K_FRIC, P.K_VFRIC, P.K_AFFR) and (code - 128) not in P.LIQUIDS:
                for c in CONTEXTS[1:]:
                    plans[(c, code)] = plans_json['%s_%d' % (c, code)]['plan']
    frames, faddr = [], {}
    blocks, baddr = [], {}
    fx_frames = set(quant_frame(fr) for key, p in plans.items() if key[1] >= 200
                    for seg in p['segments'] for fr in (seg['from'], seg['to']))
    nfw = 0
    for p in plans.values():
        for seg in p['segments']:
            for fr in (seg['from'], seg['to']):
                k = quant_frame(fr)
                if k not in faddr:
                    faddr[k] = nfw
                    words = list(k) if k in fx_frames else list(k[:10])
                    assert k in fx_frames or not any(k[10:]), k
                    frames.append(words)
                    nfw += len(words)
    nbw = 0
    for p in plans.values():
        b = param_block(p)
        if b not in baddr:
            baddr[b] = nbw
            blocks.append(sparse(b))
            nbw += len(blocks[-1])
    put('FRAMES', [x for f in frames for x in f])
    put('PARAMS', [x for b in blocks for x in b])
    sym['PARAM_COUNT'] = len(PARAM_KEYS)
    paddr = {}
    body = []
    base = at[0]
    for key, p in plans.items():
        paddr[key] = base + len(body)
        body += [len(p['segments']), sym['PARAMS'] + baddr[param_block(p)]]
        for seg in p['segments']:
            ext = bool(seg['gate'] or seg['pa'] or seg['pb'] or seg['lr'])
            body += [seg['ticks'], seg['flags'] | (0x10000 if ext else 0) | (0x20000 if seg['voiced'] else 0),
                     sym['FRAMES'] + faddr[quant_frame(seg['from'])], sym['FRAMES'] + faddr[quant_frame(seg['to'])]]
            if ext:
                body += [seg['gate'], q(seg['pa'], 8), q(seg['pb'], 8), q(seg['lr'], 8)]
    put('PLANS', body)
    idx = []
    for code in range(128, 255):
        for c in CONTEXTS:
            idx.append(paddr.get((c, code), 0))
    put('PLAN_INDEX', idx)
    put('COPY_INDEX', [paddr.get(('copy', code), 0) for code in range(128, 200)])
    sym['_used'] = at[0]
    sym['_frames'] = len(frames)
    sym['_blocks'] = len(blocks)
    assert at[0] <= ROM_WORDS, at[0]
    return rom, sym


if __name__ == '__main__':
    rom, sym = build()
    print('data ROM: %d of %d words; %d frames, %d parameter blocks' % (sym['_used'], ROM_WORDS, sym['_frames'], sym['_blocks']))
    for k, v in sorted(sym.items(), key=lambda kv: kv[1] if not kv[0].startswith('_') else 1 << 30):
        if not k.startswith('_') and k != 'PARAM_COUNT':
            print('  %-12s %5d' % (k, v))
