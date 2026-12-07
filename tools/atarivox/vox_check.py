#!/usr/bin/env python3
"""Check the AtariVox RTL against the emulator, sample for sample.

  vox_check.py avox.log [out.wav]

avox.log comes from sim/atarivox/tb_avox.sv: every byte received off the
line, the clocks at which bytes entered the buffer and serial control acted
(W power on, R clear, V "Ready", a volume written, hold), and every output
sample. First the receiver: what it did with the bytes must be what
serial_model() (Andrew Davie's SpeakJet library's sj_write_byte and
scp_byte, as docs/ATARIVOX.md describes the receiver) does with them. Then
the same events go through voxeng.py's emulator; every sample must match in
value and clock.

MIT licence, as the rest of the Pocket port's own code.
"""
import sys

import sjhw

TWO = set(range(20, 27)) | set(range(28, 31))     # the codes that take a value


def serial_model(received):
    """The bytes off the line -> what reaches the buffer and what serial control does, in order."""
    out = []
    scp = esc = arg = hold = False
    mtype = maddr = sval = 0
    for c in received:
        if arg:                                   # a command's value, whatever it is
            arg = False
            out.append(("P", c))
        elif esc:
            esc = False
            if 0x30 <= c <= 0x39:                 # a node: "\0" enters, another digit leaves
                scp = c == 0x30
                sval = mtype = maddr = 0
            elif scp:
                scp = False                       # any other character leaves...
            else:
                out.append(("P", c))              # ...or, outside the mode, goes on
        elif c == 0x5C:
            esc = True
        elif not scp:
            out.append(("P", c))
            arg = c in TWO
        elif 0x30 <= c <= 0x39 or 0x41 <= c <= 0x46:
            if c <= 0x39:
                sval = min(sval * 10 + c - 0x30, 255)     # the RTL holds the number at 255
        else:
            v, sval = sval, 0
            if c == 0x48:
                mtype = v
            elif c == 0x4A:
                maddr = v
            elif c == 0x4E:
                if mtype == 0 and maddr == 7:
                    out.append(("V", min(v, 127)))
            elif c == 0x52:
                out.append(("C", 0))
            elif c in (0x53, 0x54):
                if hold != (c == 0x53):
                    hold = c == 0x53
                    out.append(("H", int(hold)))
            elif c == 0x56:
                out.append(("R", 0))
            elif c == 0x57:
                out.append(("W", 0))
                scp = False
                mtype = maddr = 0
                if hold:
                    hold = False
                    out.append(("H", 0))
            elif c == 0x58:
                scp = False
    return out


KIND = {"P": "byte", "A": "abort", "W": "power", "C": "clear", "R": "ready", "V": "vol", "H": "hold"}


def main():
    received, events, seen, outs = [], [], [], []
    for line in open(sys.argv[1]):
        p = line.split()
        if p[0] == "S":
            received.append(int(p[2]))
        elif p[0] in KIND:
            v = int(p[2]) if len(p) > 2 else 0
            events.append((int(p[1]), KIND[p[0]], v))
            seen.append((p[0], v))
        elif p[0] == "O":
            outs.append((int(p[1]), int(p[2])))
    want = serial_model(received)
    rx_ok = want == seen
    if not rx_ok:
        k = next((i for i in range(min(len(want), len(seen))) if want[i] != seen[i]), min(len(want), len(seen)))
        print(f"receiver: {len(seen)} events, the model {len(want)}; first difference at #{k}: "
              f"RTL {seen[k] if k < len(seen) else None}, model {want[k] if k < len(want) else None}")
    words, rom, _, _ = sjhw.build()
    e = sjhw.voxeng.Engine(words, rom, sjhw.TICK_DIV)
    for ev in events:
        e.schedule(*ev)
    e.run_until(outs[-1][0] + 1 if outs else 0)
    ref = [(c, ((s + 32768) & 0xFFFF) - 32768) for c, s in e.out]
    big = sum(1 for _, s in e.out if not -32768 <= s < 32768)
    n = min(len(ref), len(outs))
    bad = [i for i in range(n) if ref[i] != outs[i]]
    print(f"{len(received)} bytes received, {len(events)} events (receiver {'as the model' if rx_ok else 'DIFFERS'}), "
          f"{len(outs)} RTL samples, {len(ref)} emulator samples, "
          f"{len(bad)} mismatches, {big} out of 16-bit range, ticks missed {e.missed}")
    for i in bad[:10]:
        print(f"  #{i}: RTL {outs[i]}  emulator {ref[i]}")
    if len(sys.argv) > 2:
        sjhw.write_wav(sys.argv[2], [s for _, s in outs])
    sys.exit(1 if bad or len(ref) != len(outs) or big or not rx_ok else 0)


if __name__ == "__main__":
    main()
