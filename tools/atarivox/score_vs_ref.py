#!/usr/bin/env python3
"""Score a SpeakJet renderer against the reference (speakjet_ref/: Andrew
Davie's library, measured from two real AtariVoxes).

    score_vs_ref.py [--set allo,fx,phrase,join] [--json FILE] RENDERER...

RENDERER is one of
    engine      the engine's program in the emulator (sjhw.py), as the FPGA plays it
    sjsynth     the Python model the engine was built from (sjsynth.py)
    port        the port of the reference's model (sjport.py)
    portx       sjport.py with the engine's noise source (sjfx.py's xorshift)
    fx          the port in the engine's integer arithmetic (sjfx.py)
    eng         the planner in integers from the data ROM (sjeng.py) playing
                through sjfx.py
    vox         the engine's program (voxsrc.py) run as Python (voxc.py): the
                engine's specification
    ref:MASK    the reference with its audit rules in MASK (decimal) turned off
    seed:N      the reference with another noise seed: what a different random
                sequence alone scores (the measure's floor for hiss and noise)
Each is scored on the same items: the 72 allophones and 55 effects alone,
and phrases (the test cartridge's, sim/vox_test.py, and the reference's own
sample phrases).

The score of an item: both renders at 48 kHz, levels in 19 third-octave
bands (100 Hz to 6.3 kHz) over 20 ms blocks, the candidate's overall level
matched to the reference's, everything more than 50 dB under the
reference's loudest block taken as that floor; then the mean absolute
difference in dB over the blocks where either is within 40 dB of it, at the
best shift up to 200 ms. 0 is identical. Also the active length's error
(blocks within 30 dB of the item's loudest), in ms. Not the reference's own
chip-calibrated score: a plain measure of how far two renders are apart.
For scale (2026-12-06): the reference's 0.4.3 release scores about 4.5 dB
on every set against its 0.5.10 here.

The reference renders with SJ_OUTPUT=atarivox: its chip samples held,
through the AtariVox's low pass, as the engine plays them. Renders are
cached in tools/atarivox/work/ (delete it after changing a
renderer). Needs numpy and scipy; builds the reference with
speakjet_ref/build.sh if it is not built.

MIT licence, as the rest of the Pocket port's own code.
"""
import argparse
import json
import os
import subprocess
import sys

import numpy as np
import scipy.io.wavfile as wavfile
import scipy.signal as sg

HERE = os.path.dirname(os.path.abspath(__file__))
REF = os.path.join(HERE, 'speakjet_ref', 'build')
WORK = os.path.join(HERE, 'work')

# the test cartridge's phrases (sim/vox_test.py --list)
VOX_TEST = {
    'hello_world': [183, 131, 145, 164, 1, 147, 151, 145, 176],
    'one_to_five': [147, 134, 141, 4, 192, 162, 4, 190, 148, 128, 4, 186, 153, 4, 186, 157, 166],
    'ready': [148, 131, 174, 128],
    'pitch_steps': [22, 60, 136, 22, 90, 136, 22, 120, 136, 22, 160, 136, 22, 200, 136, 31],
    'speed_bend': [21, 60, 183, 131, 145, 164, 1, 21, 127, 183, 131, 145, 164, 1, 31, 23, 0, 183, 131, 145, 164,
                   1, 23, 15, 183, 131, 145, 164, 31],
}
# from Andrew Davie's SpeakJet repository, samples/codes.txt (its text2speakjet's codes for samples/phrases.txt)
DAVIE_PHRASES = {
    'hello': [184, 7, 133, 146, 14, 164, 2, 147, 14, 151, 146, 176],
    'intro': [169, 129, 187, 4, 129, 167, 4, 169, 7, 133, 4, 187, 198, 14, 128, 196, 165, 131, 191, 2, 169, 7, 133, 4, 187, 198, 14, 128, 182, 4, 182, 14, 129, 198, 4, 129, 141, 187, 14, 157, 176, 4, 169, 7, 128, 4, 14, 132, 192, 7, 135, 148, 7, 128, 166, 135, 197, 187],
    'pangram': [169, 7, 133, 4, 195, 147, 14, 129, 196, 4, 170, 148, 14, 163, 141, 4, 186, 14, 135, 197, 187, 4, 165, 14, 134, 140, 199, 187, 4, 14, 164, 166, 7, 151, 4, 169, 7, 133, 4, 145, 14, 154, 167, 7, 128, 4, 175, 14, 136, 181],
    'countdown': [192, 14, 131, 141, 2, 141, 14, 157, 141, 2, 14, 154, 191, 2, 187, 14, 131, 166, 7, 133, 141, 2, 187, 14, 129, 196, 187, 2, 186, 14, 157, 166, 2, 186, 14, 153, 2, 190, 148, 14, 128, 2, 192, 14, 162, 2, 147, 14, 134, 141, 3, 145, 14, 129, 186, 191, 4, 14, 136, 186],
    'pitch': [22, 60, 7, 133, 4, 146, 14, 164, 4, 166, 14, 156, 187, 3, 22, 140, 7, 133, 4, 183, 14, 157, 4, 166, 14, 156, 187, 31],
    'speed': [21, 70, 187, 146, 14, 164, 145, 7, 128, 4, 141, 14, 163, 3, 21, 127, 7, 133, 141, 177, 4, 141, 14, 163, 4, 195, 147, 14, 129, 194, 145, 7, 128, 31],
    'stress': [14, 174, 14, 154, 141, 165, 7, 151, 3, 15, 174, 14, 154, 141, 165, 7, 151, 3, 7, 174, 14, 154, 141, 165, 7, 151, 3, 8, 174, 14, 154, 141, 165, 7, 151],
    'robot': [23, 1, 157, 4, 132, 140, 4, 7, 133, 4, 148, 14, 164, 171, 135, 191, 3, 23, 12, 157, 4, 132, 140, 4, 7, 133, 4, 148, 14, 164, 171, 135, 191, 31],
    'effects': [200, 203, 206, 209, 2, 210, 214, 217, 2, 222, 229, 230, 2, 238, 239, 252, 253, 254],
    'dtmf': [241, 242, 243, 244, 245, 246, 247, 248, 249, 250, 240, 251],
    'repeat': [26, 4, 194, 2, 26, 3, 211],
}

# sounds side by side that the library treats specially (its join rules, the formants held over a hiss, the
# read ahead of Volume and Speed): what the per-sound plans cannot hold (docs/ATARIVOX.md, "The engine's program")
_AW, _IY, _EH, _UW, _OW, _NE, _NO, _NGE, _GE, _GO, _KE, _KO, _PO, _TT, _TH, _SE = (
    136, 128, 131, 139, 137, 141, 142, 143, 178, 179, 194, 195, 199, 191, 190, 187)
JOIN_TEST = {
    'ne_go_ow': [_NE, _GO, _OW], 'no_ge_iy': [_NO, _GE, _IY], 'ne_slow_go_ow': [_NE, 8, _GO, _OW],
    'ne_fast_go_ow': [_NE, 7, _GO, _OW], 'ne_ke_ow': [_NE, _KE, _OW], 'no_ko_ow': [_NO, _KO, _OW],
    'aw_po_aw': [_AW, _PO, _AW], 'iy_po_eh': [_IY, _PO, _EH], 'aw_slow_tt_aw': [_AW, 8, _TT, _AW],
    'ay_slow_tt_ux': [132, 8, _TT, 134], 'slow_tt_aw': [8, _TT, _AW], 'eh_slow_tt_iy': [_EH, 8, _TT, _IY],
    'aw_th_aw': [_AW, _TH, _AW], 'ihww_th_rr': [162, _TH, 148], 'iy_se': [_IY, _SE], 'aw_se_aw': [_AW, _SE, _AW],
    'aw_tt': [_AW, _TT], 'iy_tt_aw': [_IY, _TT, _AW], 'go_ow': [_GO, _OW], 'go_owww': [_GO, 164],
    'go_owiy': [_GO, 156], 'aw_iy': [_AW, _IY], 'iy_aw': [_IY, _AW], 'aw_eh': [_AW, _EH], 'uw_aw': [_UW, _AW],
    'ih_ay_oh': [129, 132, 135], 'ge_ow': [_GE, _OW], 'ge_uw': [_GE, _UW], 'nge_aw': [_NGE, _AW],
    'ke_aw': [_KE, _AW], 'ke_ow': [_KE, _OW], 'ke_uw': [_KE, _UW], 'aw_th_eh': [_AW, _TH, _EH],
    'eh_th_p1': [_EH, _TH, 1],
    'vol16_after_iy': [_IY, 20, 16, _AW], 'vol127_after_aw': [20, 40, _AW, 20, 127, _IY],
    'speed60_after_aw': [_AW, 21, 60, _IY], 'speed127_after_aw': [_AW, 21, 127, _EH],
    'speed90_after_ow': [_OW, 21, 90, 134], 'speed_d1': [21, 60, 241, 21, 114, 241], 'speed_d1b': [241, 21, 127, 241],
    'vol_fx': [200, 20, 20, 201],
}


def items(sets):
    out = []
    if 'allo' in sets:
        out += [('allo', 'a%d' % c, [c]) for c in range(128, 200)]
    if 'fx' in sets:
        out += [('fx', 'f%d' % c, [c]) for c in range(200, 255)]
    if 'phrase' in sets:
        out += [('phrase', 'q_' + k, v) for k, v in VOX_TEST.items()]
        out += [('phrase', 'p_' + k, v) for k, v in DAVIE_PHRASES.items()]
    if 'join' in sets:
        out += [('join', 'j_' + k, v) for k, v in JOIN_TEST.items()]
    return out


def render(who, name, codes):
    tag = who.replace(':', '_')
    os.makedirs(os.path.join(WORK, tag), exist_ok=True)
    path = os.path.join(WORK, tag, name + '.wav')
    if os.path.exists(path):
        return path
    q = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    args = [str(c) for c in codes]
    # the reference's AtariVox output: its samples held, through the board's low pass (what the engine does too)
    env = {**os.environ, 'SJ_OUTPUT': 'atarivox'}
    if who == 'ref':
        subprocess.run([os.path.join(REF, 'sjwav'), '-o', path] + args, env=env, **q)
    elif who.startswith('seed:'):
        # the reference with another noise seed: the measure's own floor for a different random sequence
        subprocess.run([os.path.join(REF, 'sjwav'), '-o', path] + args, env={**env, 'SJ_SEED': who[5:]}, **q)
    elif who.startswith('ref:'):
        subprocess.run([os.path.join(REF, 'sjwav_audit'), '-o', path] + args, env={**env, 'SJ_AUDIT_OFF': who[4:]}, **q)
    elif who == 'engine':
        subprocess.run([sys.executable, os.path.join(HERE, 'sjhw.py'), path] + args, **q)
    elif who == 'sjsynth':
        subprocess.run([sys.executable, os.path.join(HERE, 'sjsynth.py'), path] + args, **q)
    elif who == 'port':
        subprocess.run([sys.executable, os.path.join(HERE, 'sjport.py'), path] + args, **q)
    elif who == 'portx':
        subprocess.run([sys.executable, os.path.join(HERE, 'sjport.py'), path] + args,
                       env={**os.environ, 'SJ_NOISE': 'xorshift'}, **q)
    elif who == 'fx':
        subprocess.run([sys.executable, os.path.join(HERE, 'sjfx.py'), path] + args, **q)
    elif who == 'eng':
        subprocess.run([sys.executable, os.path.join(HERE, 'sjeng.py'), path] + args, **q)
    elif who == 'vox':
        subprocess.run([sys.executable, os.path.join(HERE, 'voxc.py'), path] + args, **q)
    else:
        raise SystemExit('unknown renderer ' + who)
    return path


CF = 100 * 2 ** (np.arange(0, 19) / 3)


def bands(path):
    rate, x = wavfile.read(path)
    x = x.astype(float)
    if x.ndim > 1:
        x = x.mean(1)
    if rate != 48000:
        g = np.gcd(48000, rate)
        x = sg.resample_poly(x, 48000 // g, rate // g)
    x = np.concatenate([x, np.zeros(1920)])
    f, _, z = sg.stft(x, 48000, nperseg=1920, noverlap=960, boundary=None)
    p = np.abs(z) ** 2
    b = np.stack([p[(f >= c / 2 ** (1 / 6)) & (f < c * 2 ** (1 / 6))].sum(0) for c in CF])
    return 10 * np.log10(b + 1e-12)


def score(ref, test):
    a, b = bands(ref), bands(test)
    b = b + 10 * np.log10((10 ** (a / 10)).sum() / (10 ** (b / 10)).sum())
    top = a.max()
    fl = top - 50
    a, b = np.maximum(a, fl), np.maximum(b, fl)

    def active(m):
        l = 10 * np.log10((10 ** (m / 10)).sum(0))
        i = np.where(l > l.max() - 30)[0]
        return (i[-1] - i[0]) * 20 if len(i) else 0
    n = max(a.shape[1], b.shape[1]) + 24
    ap = np.full((a.shape[0], n), fl)
    ap[:, 12:12 + a.shape[1]] = a
    best = None
    for sh in range(-10, 11):
        bp = np.full((a.shape[0], n), fl)
        bp[:, 12 + sh:12 + sh + b.shape[1]] = b
        m = (ap.max(0) > top - 40) | (bp.max(0) > top - 40)
        d = float(np.abs(ap - bp)[:, m].mean())
        best = d if best is None else min(best, d)
    return best, active(b) - active(a)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--set', default='allo,fx,phrase')
    ap.add_argument('--json')
    ap.add_argument('--against', default='ref', help='score against this renderer instead of the reference '
                    '(fx --against portx: what the integers cost, the noise sample for sample the same)')
    ap.add_argument('who', nargs='+')
    a = ap.parse_args()
    if not os.path.exists(os.path.join(REF, 'sjwav_audit')):
        subprocess.run([os.path.join(HERE, 'speakjet_ref', 'build.sh')], check=True)
    sets = a.set.split(',')
    res = {}
    for who in a.who:
        for kind, name, codes in items(sets):
            d, t = score(render(a.against, name, codes), render(who, name, codes))
            res.setdefault(who, []).append({'set': kind, 'item': name, 'db': round(d, 3), 'len_ms': int(t)})
    print('%-14s %-7s %4s %9s %9s %12s' % ('renderer', 'set', 'n', 'mean dB', 'median', 'len err ms'))
    for who, r in res.items():
        for s in sets:
            x = [e for e in r if e['set'] == s]
            d = np.array([e['db'] for e in x])
            t = np.array([abs(e['len_ms']) for e in x])
            print('%-14s %-7s %4d %9.2f %9.2f %12.0f' % (who, s, len(x), d.mean(), np.median(d), t.mean()))
    if a.json:
        json.dump(res, open(a.json, 'w'), indent=1)


if __name__ == '__main__':
    main()
