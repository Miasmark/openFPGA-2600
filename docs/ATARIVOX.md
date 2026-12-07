# AtariVox: notes and plan

Status: in the core from 2.2.1, behind `POCKET_ATARIVOX` (`src/fpga/core/atarivox/`),
on whenever the SaveKey is and *AtariVox Voice* is not Off. The SaveKey half
of the AtariVox (the 24LC256 EEPROM) has been in the core since 2.0.8. The
voice is a speech engine of our own design ("The engine", below), playing
our own sound tables, since the SpeakJet's are not published.

## The device

The AtariVox plugs into controller port 2. It holds:

| Part | Port 2 pins | In the core |
|---|---|---|
| 24LC256 EEPROM | I²C on pins 3/4 (RIGHT, LEFT) | Yes, as the SaveKey |
| SpeakJet speech chip (Magnevation) | Serial in on UP; "buffer half full" back on DOWN | No |

## The serial line (seen in simulation)

From Bob Montgomery's AtariVox Speech Tester (2007), run in `sim/tb_load`
with `+voxlog`:

- **Data:** port 2's UP pin, RIOT port A bit 0. The game leaves the output
  register's bit at 0 and toggles the **direction** bit (`SWACNT` bit 0):
  1 drives the pin low, 0 lets it float high. 8 data bits, no parity,
  1 stop bit, not inverted, least significant bit first.
- **Rate:** one bit every 62 CPU cycles: about 19,250 baud at 1.19 MHz, the
  AtariVox's 19,200.
- **Flow control:** before each byte the driver reads port 2's DOWN pin
  (`SWCHA` bit 1) and sends only while it is high. Unconnected, it reads
  high.
- **Pacing:** the tester sends one byte a frame, in vertical blank.
- With fire pressed, `+voxlog` logs the 29 bytes of the tester's "Go fish"
  phrase exactly as stored in the cartridge.

So the core already delivers the signal; the voice side is what's missing.
`tb_load`'s `+voxlog` samples the line in the middle of each bit. Its
`+fireat` presses joystick bit 4, not this core's fire (the A button, bit
9); use a `+joyscript` such as `800 0200` / `950 0000`.

## The SpeakJet (from Magnevation's User's Manual, 2004)

**Synthesizer.** 8,192 samples a second; PWM out on a 32 kHz carrier.

| Register | What |
|---|---|
| 0 | Envelope frequency (the voice's pitch) |
| 1-5 | Oscillator 1-5 frequency, 0-3999 Hz |
| 6 | Distortion, 0-255: noise on oscillators 4 and 5 |
| 7 | Master volume, 0-127 |
| 8 | Envelope control: bits 1:0 wave (saw, sine, triangle, square); bit 6 envelope on oscillators 1-3; bit 7 half envelope on 4 and 5 |
| 11-15 | Oscillator 1-5 volume, 0-31 (oscillators 1-3 together at most 63) |

Mixer 1 adds oscillators 1-3, mixer 2 oscillators 4 and 5; mixers 3 and 4
apply the envelope; mixer 5 sums and applies the master volume.

**Command set (Table D).**

| Code | Meaning |
|---|---|
| 0-6 | Pauses: 0, 100, 200, 700, 30, 60, 90 ms. 1-3 ramp the volume while the formants change; 4-6 wait for silence first |
| 7, 8 | Next sound fast (half length), slow (one and a half) |
| 14, 15 | Next sound stressed, relaxed |
| 16 | Wait for a start command |
| 20, X | Volume, 0-127 (default 96) |
| 21, X | Speed, 0-127 (default 114) |
| 22, X | Pitch in Hz, 0-255 (default 88) |
| 23, X | Bend, 0-15 (default 5): shifts the oscillator frequencies, deep and hollow to high and metallic |
| 24, X / 25, X | Output port control and value |
| 26, X | Repeat the next code X times |
| 28, X / 29, X | Call / go to an EEPROM phrase |
| 30, X | Delay X × 10 ms |
| 31 | Reset volume, speed, pitch and bend to defaults |
| 128-199 | The 72 allophones, with lengths (Table E) |
| 200-254 | Effects: robot, alarm, beep, "biological" (10 each), DTMF 0-9 * #, sonar ping, pistol shot, "WOW" |
| 255 | End of phrase |

**Serial control mode.** `\` (`$5C`) starts an escape. `\0` enters a mode
that sets synthesizer registers directly (`8J0N`, `1J500N`, ...); a
backslash and another digit is another node, and a backslash and any other
character leaves the mode. Inside it, `R` clears the 64-byte buffer, `V`
says "Ready", `W` resets, `X` leaves, `S` and `T` stop and restart speaking.
A receiver has to recognise all of it, at least so as not to speak it. Star
Raiders (7800, 2026) opens with `\V0 ` and its speech; the first version of
the receiver took `\V` as entering the mode and swallowed the rest (fixed in
2.2.2). A backslash is only an escape where a code could start: the byte
after a command that takes a value (20-26, 28-30) is that value, so Pitch 92
(`22, 92`) sets the pitch. The first receiver took that 92 as an escape and
lost the pitch and the next two sounds (fixed after 1.1.0).

**Not published:** the "MSA" database, the oscillator settings and
movements behind each allophone and effect. Ours will be written by ear.

## What games send: Stratovox

The Stratovox demo ROM (Champ Games, 2024; its AtariVox output disabled)
still holds the full game's phrase table (bank 5 from `$5D93`, "Game over"
in bank 4 at `$4C8C`):

- **Every phrase starts with the defaults:** `VOL=96 SPEED=114 PITCH=88
  BEND=5`, then allophones with `FAST` and `SLOW`, ending `$FF`. "Help me" is
  `HE EHLL PO MM IY IY`; "Save me" `SE FAST EYIY FAST IY SLOW VV MM IY IY`;
  "Hurry" `HO AXRR IY`; "Game over" steps the pitch between 68 and 86.
- **Before each phrase it sends `\0RX`:** serial control mode, clear the
  buffer, exit. A new phrase cuts off the one playing.
- **`\0RVX`** makes the chip say "Ready" in its own built-in phrase (the `V`
  acknowledge command). That is the "Ready." at the start of the game. In a
  clean recording it lasts 370 ms at a flat 69 Hz.
- One entry plays alarm A5 five times: `RESET REPEAT=5 A5`.

So the receiver must handle serial control mode at least for `R` (clear the
64-byte buffer), `V` (say "Ready") and `X`, and must never speak the escape
bytes.

## What games send: Juno First

The Juno First demo ROM (Champ Games; AtariVox output disabled, speech by
Glenn Saunders) holds the full game's phrases in bank 0 (`$0969`-`$0F8x`).
They are far from plain speech: pitch and speed change on almost every
sound, with sounds repeated to hold and bend them. The title phrase:

    VOL=127 SPEED=90 JH PITCH=170 UW NO PITCH=90 OW, OW x7 with the pitch
    110 to 162, OWWW P0 FF, RR x5 with the pitch 200 down to 100, SO TT

Rendered from these codes at the manual's lengths, our model lasts 1.38 s
against 1.35 s for the real chip in a clean recording of the game's title:
the timing model (lengths from Table E, speed scaling, repeats) holds.
The timbre does not yet: the real voice keeps its energy in a few low
bands, while ours has buzz and hiss well up the spectrum.

## Sound settings measured against the real chip

Phrases whose exact codes are known (from the games' ROMs) and which are
clean in recordings: Juno First's title and "Foolish human", Stratovox's
"Game over". The voice's pitch steps line each sound up; formants are read
where the pitch is low or the sound is held across several pitches (at
high pitch the readings land on the voice's harmonics).

| Sound | Real chip (Hz) | Source | Status |
|---|---|---|---|
| `OW` | 490-500 / 900-908 | "Juno", "over", the alphabet's O | Textbook values matched |
| `AX` | 520 / 1,515 / 2,400 | "Game over" (`AXRR` start) | Textbook values matched |
| `RR` | 435-440 / 1,300-1,336 / 1,730-1,796 | "First" (`RR` x5), "over" (`AXRR` end), the alphabet's R | Set; was a consonantal R |
| `UX` | 605 / 1,335 | "human" (held while the pitch rises) | Set |
| `IH` | ~300 / 1,775 / 2,520 | "Foolish" | Set |
| `MM` | ~280 / 1,150 / 2,200 | "human", "Game" | Set |
| `EY` | 480 / 1,870 / 2,460 | "Game" (`EYIY` start) | Set |
| `EH` | 590 / 1,650 | the alphabet's F, L, M, N, S (identical in all five) | Set |
| `AW` | 610 / 1,030 | the alphabet's R (`AWRR` start) | Set |

**Lengths, by type of sound.** Magnevation's Phrase-A-Lator dictionary
(1,452 words with exact codes) identifies the demo recording's A-Z word
list (activated, basic, correct, ... x-ray). Aligning 20 of those words with
our render of their codes, 118 sounds in all, gives real / manual length:
vowels 1.41, nasals and liquids 1.33, hiss 1.25, glides 1.22, stops 0.85.
With these the 20 words come to 1.03 of the real total (0.83-1.15 per
word; one overall factor gave 0.86-1.45). Two more rules, from
phrases that hold vowels and change speed: a sound that repeats the one
before keeps the manual's length (no transition to make), and speed scales
length by about 2% a step, exp(-0.02 (speed - 114)), so speed 80 is about
twice as long as 114. Fitted to rubyQ's title (speed 80, bend 0) with Juno
First's phrases (90-127). All five reference phrases now come within about
7%: Juno First 1.42 / 1.40 s, "Foolish human" 1.22 / 1.26, Stratovox's "Game
over" 0.98 / 1.05, rubyQ's "Ru-" and "-by" 0.38 / ~0.41 and 0.32 / ~0.30.

The alphabet recording loses everything above about 1.6 kHz, so it gives
only F1 and a low F2: no reading of `IY`, `IH` or other high-F2 vowels.
Its letters start about every 0.3-0.35 s from 6.05 s (A), E at 7.43 s.

Also: the hiss sits about 20 dB under the vowels; F is quiet (22-32 dB under
the vowel in "Gorf" and "Juno First") and mostly below 1.5 kHz; after a
voiced stop the voice fades in over about 100 ms ("Gorf"); the voice is periodic at exactly the commanded pitch, so the
tone oscillators restart every pitch period; phrases run about 1.2 times
the manual's lengths. `tools/atarivox/sjsynth.py` has all of these.

## Measured from recordings of the real chip

A demonstration recording (effects, then the alphabet; no music behind it)
gives these, at the chip's default settings:

- **Voice pitch: 87 Hz,** flat through the whole alphabet: the manual's
  default of 88. So the demo used default settings, and is a fair reference.
- **Output filter:** the long-term spectrum falls steeply above 2 kHz
  (-22 dB at 2.5 kHz, -43 dB near 4 kHz, re 100-500 Hz). One two-pole
  low-pass at about 2,200 Hz on the model's output brings it to within
  3.4 dB, against 13-14 dB without: the low-pass after the SpeakJet's PWM
  output (the manual's Figure 1), which the AtariVox board has.
- **Glides between sounds are straight lines** in the spectrogram: linear
  interpolation of the oscillator frequencies, as the model does.
- **Harmonic density** in 0-2 kHz is between what a sine and a saw voice
  envelope give, nearer the sine.
- **Effects** are stacks of three parallel tones that sweep and step: data
  for the effect tables, once the codes behind each can be identified.

A clip of Juno First saying its title is clean too (the game silences
everything else for that one phrase) but sounds quite different: its
codes (above) hold and bend the vowels with repeats and pitch steps.

## A retail game in simulation: Juno First

The full Juno First (plain bank switching) runs in `tb_load` with the SaveKey
on (`+sk_on`): it finds the AtariVox's EEPROM (150 SCL edges) and, once fire
starts a game (not during the title animation: a press at 3 s was ignored,
6 s worked), speaks:

- **6.03 s:** the title phrase, 75 bytes, exactly the codes in the demo ROM's
  phrase table, one byte a frame (16.7 ms), 1.23 s to send.
- **8.63 s:** "wave one", 16 bytes built in RAM (not stored in the ROM):
  `96 21 118 22 64 23 4 WW EYIY VV 0 WW 14 AW 8 NE` (speed 118, pitch 64,
  bend 4; a stressed "one" with a slow AW).

Stella logs the same bytes in real time: the title phrase and "wave one"
match the simulation byte for byte, the bare 96 included. So the
simulation's serial decoder is right, and the game itself sends 96 without
the 20 in front.

- **Why the 20 is missing:** every stored phrase starts `20 96` (`VOL=96`).
  The game sends each phrase through one routine (bank 0, $F8E4/$F8EC),
  which reads `($99),Y` from the index in $93 and sends until $FF, one byte
  per frame. A phrase that comes in at $F8EC starts from whatever $93
  already holds. The menu code also writes $93, so the built phrases
  probably skip byte 0.
- **It is harmless:** 96 is a reserved code the chip ignores, and the
  volume stays where the last phrase left it.

### Phrases logged with Stella

`tools/atarivox/stella_voxlog.py` runs the logging against Stella 6.7
instead of the simulation: a game minute takes a minute, not hours. It
writes the same log format, takes a screenshot as each phrase starts, and
its docstring has the setup. Four sessions with no skill (hands off, twice; firing without moving;
firing while moving) gave:

| When | Phrase | Codes | Says |
|---|---|---|---|
| Game start | Stored `$0969` | `JH UW NO OW... RR... SO TT` | "Juno First" (title) |
| Each wave's start | Built in RAM | `WW EYIY VV`, then the number | "wave one", "wave two" (`8 TT IHWW`, a slow "two") |
| Game over | One of 8 stored taunts, at random (below) | | |

The four sessions ended on three different taunts. Both hands-off games
ended on "why why why why": with the same input, the game ends on the same
frame.

**How the taunt is picked** (bank 0, $F715): `LDA $81 / AND #7 / TAX`,
then the pointer comes from `$FD00,X` (high bytes) and `$FD08,X` (low
bytes). $81 is an 8-bit LFSR (`ASL`, then `EOR #$CF` on carry, at $F1B1),
seeded with $0F at power-on and stepped as the game runs. So the taunt
depends on exactly when the game ends.

The table, in index order:

| X | Phrase | Sounds (controls left out) | Says |
|---|---|---|---|
| 0 | `$0D10` | `IYUW HE AY VV`, `FF`, `EY` x6 with the pitch 210 down to 95, `EYIY LE ED` | "you have failed" |
| 1 | `$0D4B` | `FF UW LE IH SH`, `HO IYUW MM UX`... `NE` | "foolish human" (the clip measured above) |
| 2 | `$0D7C` | `IYUW SE LE EH SE SE`, `MM AY MM UX LE` | "useless mammal" |
| 3 | `$0DA8` | `WW AY` x4, pitch 180 down to 150 | "why why why why" |
| 4 | `$0E00` | `IY OWRR UX`, `DO UX MM`, `DO UX UX UX MM` | "your doom... doooom" |
| 5 | `$0E39` | `IYUW`, `GO AW TT`, `OW` x5 `NE DO` | "you got owned" |
| 6 | `$0E6B` | `PO UX TH EH TT IH KE`, `AXRR TH TH LE IH IH NGE` | "pathetic earthling" |
| 7 | `$0E9A` | `IYUW LO UW` x7 `ZZ ZZ SO` x3 | "you lose" |

The remaining stored phrases (`$0F00`/`$0F08`, `$0F46`) still need play
that reaches later in the game, which blind input doesn't.

The chip is never starved: in our model the title phrase lasts 1.60 s from
its first sound, longer than its bytes take to arrive, so arrival never
holds up a sound and the timing comparisons above hold. Speaking on
real-time arrival is still how the FPGA version will work.

## Which AtariVox games the core can run

Several AtariVox games are ARM cartridges. Before 2.2.1 the Pocket build
left them out (`NO_ARM_MAPPER`; they got the unsupported-cartridge screen).
From 2.2.1 DARIA runs them (`docs/DARIA_CORE.md`):

| Game (Champ Games demo ROMs) | Scheme | Runs in 2.2.1 |
|---|---|---|
| Juno First | plain bank switching | Yes |
| Stratovox | DPC+ | Yes, with DARIA |
| Wizard of Wor Arcade | CDFJ (detected as CDF) | Yes, with DARIA |
| Gorf Arcade | CDFJ | Yes, with DARIA |
| rubyQ | CDFJ (revision 2) | Yes, with DARIA |

Their phrase tables can still be read from the ROMs (above). With DARIA their
speech can also be logged in whole-core simulation, as Stratovox's is below.
So the AtariVox's usefulness on the Pocket depends on DARIA too, beyond
homebrews on plain bank switching (Juno First, the speech testers).

## The engine

The FPGA was short of logic and long on block RAM and multipliers after
DARIA (2,855 ALMs and 113 M10K free), so the voice is a small processor
built for the job rather than hand-wired logic. It spends block RAM and one
multiplier. One program does both of the SpeakJet's jobs: it reads codes,
and it computes the sound.

| Part | What |
|---|---|
| `avox_rx.sv` | The serial input: 8N1, a bit every 744 clk_sys; a command's value byte taken as it is; serial control mode as Andrew Davie's library has it (`\0` enters; `\` and another digit or character, or `X`, leaves; outside the mode `\` and a non-digit passes the character on; R clears the buffer and lets the sound playing finish, W powers on (buffer, voice and controls), S holds and T releases the voice, an N write to register 7 sets the volume at once, V says "Ready"; the rest is swallowed); the 64-byte buffer, with DOWN low from 32 bytes |
| `avox_engine.sv` | 4 clocks an instruction (3.6 million a second); 128 registers and 896 words of data memory in two block RAM copies; one 27x27 multiplier (also by a 16-bit constant, `muli`); a 20,480 x 20-bit data ROM; a 5,120 x 42-bit program ROM (13-bit program counter); two 32-bit xorshift noise sources; a 16-sample output FIFO read at every tick |
| `atarivox.sv` | The 16,052 Hz tick (892 clk_sys, 884 on the PAL clock: two a chip sample at 8,026 Hz) and the two above; the engine's sample two bits down for the mix |
| `tools/atarivox/voxsrc.py` | The program, in a small part of Python: the planner (codes in, each sound's plan out as a record: segments, frames, parameters) and the synthesizer (Davie's model: chip samples, the AtariVox's low pass every tick). Run as Python it is the specification |
| `tools/atarivox/voxc.py` | Runs voxsrc.py as Python (the specification), and compiles it to the engine's instructions |
| `tools/atarivox/vox_rom2.py` | The data ROM: the plans, the allophone table and the tables (below, "The port") |
| `tools/atarivox/voxeng.py` | The instruction set, an assembler, and an emulator that matches the RTL clock for clock |

The first engine (1.1.0: `voxprog.py`, `vox_rom.py`, `sjsynth.py`'s
model) is in the repository's history; this one plays Andrew Davie's
measured model (below, "The port").

**Checks.** The new engine's are below ("The engine's program", then
Checks). The first engine's (1.1.0) on its own in Quartus were 420 ALMs,
17 M10K and 1 DSP; in the full build with DARIA (2.2.1, seed 2), 15,839
ALMs (86%), 212 M10K and 13 DSP, the tightest path DARIA's guard pair.
The new engine's full build (Quartus in CI) meets timing.

**Mixing.** A real AtariVox has its own audio jack. Here the voice is mixed
into both channels: x4, x8 or x16 (*AtariVox Voice*: Quiet, Normal, Loud).
The mix takes the engine's sample two bits down, which keeps the first
engine's level: speech at volume 96 peaks near +-1,700, the effects near
+-2,900 (up to +-5,700 at Volume 127). A TIA channel swings 0-21,844 as a
square wave: the first test build's x1, x2 and x4 left the voice hard to
hear even on Loud (owner's hardware test), so each level moved up two
steps. On Loud the loudest effects reach past full scale (at volume 96,
924 of 1.3 million samples over the test items; at 127, 7,037), so above
24,576 the voice rises at an eighth of the slope, a soft knee that rounds
those peaks off instead of clipping them, then is limited to +-32,767 on
top of the core's output.

## The plan

| Step | What | Status |
|---|---|---|
| 1 | Log what games send (`+voxlog`, or Stella with `stella_voxlog.py`) | Done: the speech tester, Juno First |
| 2 | Prototype the synthesizer and sound tables in Python (`sjsynth.py`), tuned against recordings | Done; tuning goes on |
| 3 | Test cartridge (`sim/vox_test.py`) | Done |
| 4 | The FPGA engine, its program and ROM (above) | Done, in simulation |
| 5 | Into the core (`POCKET_ATARIVOX`), with the menu setting | Done; whole-core simulation with Juno First and Stratovox; on hardware it says its words clearly at every level (second test build) |
| 6 | The port of Andrew Davie's measured SpeakJet model (below, "The port") | Done in simulation: the program equal to its specification on every test item, the RTL to the emulator on every unit test; a hardware build next |

## The port

**The reference.** Andrew Davie's SpeakJet library
(<https://github.com/andrew-davie/SpeakJet>, MIT licence) is measured from
recordings of two real AtariVoxes: every allophone's formants, levels and
lengths, the chip's true rate (about 8,026 Hz, not the manual's 8,192), the
voice's pulse, the output filter, how sounds join. Its own score puts its
allophones at about the distance between two real recordings of the chip.
It is now the reference this voice is measured against
(`tools/atarivox/speakjet_ref/`: `build.sh` fetches it at a pinned commit,
nothing of it is committed).

**The measure.** `tools/atarivox/score_vs_ref.py` renders the 72 allophones,
the 55 effects and 16 phrases through a renderer and through the reference
(its AtariVox output: the chip's samples held, through the board's low
pass), and compares their levels in third-octave bands over 20 ms blocks:
the mean difference in dB (0 is identical) and the error in length. For
scale, the reference's own 0.4.3 release scores about 4.5 dB on every set
against its 0.5.10.

**The choice (2026-12-06, the owner): the model's data and core rules in
our engine, not the library on a CPU.** Measured with the library's own
switches, its 35 special-case rules matter only where sounds join; six of
them do most of that (15, 17, 18, 19, 33, and 3). A small engine can carry
the data and those rules; a RISC-V running the library would cost about
four times the logic.

**The specification: `tools/atarivox/sjport.py`.** What the engine is to
compute, in Python, as `sjsynth.py` was for the first engine:

- *Plans.* `speakjet_ref/dump_plans.c` (ours) writes every sound's plan as
  the library makes it (`sj_plans.json`): its segments (the frames it moves
  between: three formants and their levels, a noise band, a level; lengths
  in ticks; voicing and flags) and its own parameters (attack, release,
  onset, the noise's high pass, a stop's low pulse, an effect's burst,
  wobble and peaking filters). Alone, after a pause, after a voiced and
  after an unvoiced sound; and each allophone's Repeat copy. These are the
  ROM's data.
- *At run time:* the controls (Speed with its three laws, Pitch, Bend,
  Volume, Fast, Slow; rule 8, vowels longer at a high Pitch); a vowel's
  move from where the voice is, 5 ms per ERB of F1 or F2 distance; glides'
  hold and move; the joins (start from the last voiced frame without the
  attack; the sound before ends without its release, cut by the overlap;
  vowels, glides, WW and RR cut by 64 - 7.5 d ms plus a few sounds' terms,
  rules 19 and 33; nasal and vowel overlaps, rule 17; none into TT, rule
  15; a voiced stop into a vowel, rule 18); stops built as the library's
  add_stop (the closure from the sound before, Speed and rules 1-7, then the
  release from its table); Repeat copies; pauses.
- *Every sample:* the library's tick() at 8,026 Hz: the voice's period
  (floor(65536 / step) + 1 ticks), its pulse (a step, then a fall over 58
  ticks), three formants restarting every period, a noise band through a
  two-pole resonance and two high passes, a stop's low pulse, the effects'
  tones, sweeps, gates, comb and peaking filters; then the output stage
  (the volume's measured curve, the bed, a 40 Hz high pass) and the
  AtariVox's low pass (two poles at 1,609 Hz, Q 0.462, and a zero).

| Renderer (2026-12-06) | Allophones | Effects | Phrases | Phrase length error |
|---|---|---|---|---|
| This engine (`sjhw.py`, as the FPGA plays it) | 8.6 dB | 10.8 dB | 9.6 dB | 340 ms |
| `sjsynth.py` | 8.0 | 10.0 | 9.1 | 338 |
| The reference without its 35 special rules | 0.32 | 0.02 | 2.29 | 39 |
| **`sjport.py`** | **0.16** | **0.01** | **0.81** | **4** |

**The engine's arithmetic: `tools/atarivox/sjfx.py`.** The same model with
the per-sample synthesizer in integers, as the engine will compute it: the
operations voxeng.py has (32-bit adds, the 27 x 27 multiply shifted by 0,
7, 12 or 16, the half-sine table), divisions once a segment or a voice
period, frequencies in Hz Q12 turned into 32-bit phase steps, levels Q20
while they glide, the noise filters' coefficients Q16, and the AtariVox's
low pass run every engine tick (16,052 Hz) on the held chip sample. Two
findings:

- *The noise source.* The first engine's 16-bit LFSR, read as a word, gives
  each sample as the one before shifted by a bit: nothing like white noise.
  The new engine needs a better one; sjfx.py uses a 32-bit xorshift (13, 17,
  5), stepped once a read, a few dozen LUTs in the RTL.
- *What a different random sequence alone costs.* The measure compares
  renders block by block, so two hisses with the same spectrum and different
  noise still differ: the reference against itself with another seed scores
  1.18 dB on the allophones, 1.33 on the effects and 0.68 on the phrases
  (`score_vs_ref.py seed:N`). The port (sjport.py) uses the reference's own
  sequence, so its figures above sit under that floor.

Everything per sample is integer: the effects' smoothing and leaps, their
slow wander and level wobble (a second xorshift, `in 6`), the hiss's
thump, an effect's burst, a stop's low pulse, the swept noise (its
coefficients at 33 points of the sweep), the voice's period (a table for
the speech's, a division for an effect's pulse) and the noise filter's
coefficients (the sine table, a table of exp(-pi nw / rate) on 16 Hz
steps, a square-root table); once a segment, per-tick factors by
exp(c / n) as 1 + x + x^2/2 + x^3/6.

What the integers cost, sjfx.py against sjport.py with the same noise
sources (`score_vs_ref.py --against portx fx`): allophones 0.37 dB, effects
0.65, phrases 0.28; against the reference about the floor above plus that.

**The engine's budget.** At 4 clocks an instruction on clk_sys and a tick
of 16,052 Hz the engine has about 446 instructions a chip sample. Counted
on the integer model: a voiced sample about 90, a hiss about 115, the
heaviest effect about 240, the AtariVox's low pass about 12 a tick; the
planner takes the rest. A sample that runs past a tick is fine (the tick is
latched); only a tick raised while one is pending is lost.

**The data ROM and the planner in integers: `tools/atarivox/vox_rom2.py`,
`tools/atarivox/sjeng.py`.** The plans become data: 544 distinct frames
(a speech frame ten 20-bit words, an effect's fourteen), 135 parameter
blocks (a mask, then the parameters that aren't zero), each sound's plan
and its context plans (only the nasals' and fricatives', the only ones that
differ from the solo plan), the Repeat copies, the allophone table, and the
tables the planner and synthesizer read (sine, envelope, reciprocals,
Speed's laws, ERB on 16 Hz steps, levels in 1/40 dB steps, Bend, rule 8's
Pitch factor): 19,228 of 20,480 words. `sjeng.py` plans from that image
alone, in the engine's operations (lengths by the multiply, milliseconds
Q12 to ticks by one multiply, rounding as the engine will), and plays
through sjfx.py's synthesizer. Against sjport.py's planner over 288
settings of Speed, Pitch, Bend, Fast and Slow on every item, 849 of 88,308
sounds differ, each by one tick; the renders score 0.00 dB against
sjfx.py's (`score_vs_ref.py --against fx eng`), and against the reference
1.46 / 1.51 / 1.15 dB (allophones, effects, phrases), the noise floor
above plus the integers' cost.

**The engine's program: `tools/atarivox/voxsrc.py`, `voxc.py`.** The
planner and the synthesizer are written once, in a small part of Python
(integers; the engine's multiply, shifts through it, the data ROM, state
in `g`). Run as Python (`voxc.py`, the `vox` renderer) it is the engine's
specification: 1.43 / 1.45 / 1.14 dB against the reference (allophones,
effects, phrases), the noise floor above. `voxc.py` compiles the same
functions to the engine's instructions: functions called from one place
written into their callers, locals sharing registers where their lives
don't overlap, the synthesizer's busiest state in pinned registers. 5,040
of 5,120 program words, 682 of the 768 data words a save state keeps. (The
program ROM has 5,120 words, not 8,192: the core used 290 of the device's
308 M10K blocks, and a 42-bit word takes 21 blocks per 4,096 words. It is
two ROMs, 4,096 and 1,024 words, 21 and 5 blocks: as one 5,120-word ROM
Quartus took 39 and filled the device; as two the build
uses 295 of 308.)

How it runs: the planner reads codes and writes each sound into one of two
record buffers once the sound playing has 120 samples left; at every
function entry and loop it polls `in 0`, and while the output FIFO has room
for two samples the synthesizer computes a chip sample and puts it through
the low pass twice. Whether a sound runs into the next is read then, by
looking ahead in the FIFO (`out 1` / `in 4`) past the codes the library's
look-ahead steps over (Fast, Slow, Stress, Relax, Wait, Volume, Speed,
Pitch, Bend, Repeat; anything else, Reset included, ends the phrase): as
late as the library reads it, so bytes a game sends one a frame or at the
serial line's speed have arrived (read when the sound was planned, a
phrase fed that way broke into separate sounds, 10-40 ms gaps between
them). Serial control reaches the program as `in 0`'s flags: W stops the
voice and resets the controls, R drops the sound planned next (the one
playing plays on), S..T starts no record, an N write to the volume
(`in 5`) takes effect on the sound playing.

The planner also does what the library does between particular sounds,
none of which the per-sound plans (played alone or after a pause, a voiced
or an unvoiced sound) can hold:

- *Run-ons and overlaps:* NE or NO into GO or GE runs on 18 ms (43 before
  a Slow, none before a Fast; the library's AUD 12); NE or NO into KE or KO
  does not overlap (13); a sound before a slowed TT runs on 40 ms unless a
  pause follows the TT (14); a slowed TT releases 15 ms longer into a
  voiced sound; PO after a vowel overlaps the next voiced sound by 20 ms;
  nothing overlaps into TH (16); TH between a voiced sound and another
  plays 25 ms longer (11).
- *A sound's tail:* into SE, F2 and F3 bend to ZZ's over the last 40 ms
  (27); a vowel or glide into TT takes F2 to 1600 Hz over its last 20 ms
  (28); GO before OW, OWRR, OWIY or OWWW releases on F2 1430 and F3
  1920 Hz (32). These split segments and add frames in the record
  (`split_at`, `anticipate`).
- *A vowel's start:* after GE or NGE it is longer by 8 (6) ms per ERB of
  F2 (9); after KE it glides from the velar locus, F1 300 and F2 2100 Hz
  (10); after a voiced stop (not GE, GO) it starts at its own level; its
  move from the last sound takes 5 ms per ERB from where the voice is,
  which after a hiss or a pause under 70 ms is where the last voiced sound
  left the formants (the library's `fhold`; SE and TT leave F1 400, F2
  1600 Hz); after a voiced stop or a nasal its voice has no long first
  period (22). AW fades in over 20 ms before an unvoiced sound or LE (23).
  Reset clears the last sound and the held formants with the controls.
- *Read ahead:* Volume or Speed straight after a sound is carried out in
  that sound's last 30 ms (an effect that fades: at its last segment), as
  the library's `read_ahead`: the level at once, the rest of the sound
  rescaled by the new Speed (the segment playing from the next tick, its
  decays at their old rate).

On pairs each of these touches (`score_vs_ref.py --set join`: NE GO OW, AW Slow
TT AW, GE OW, KE AW, ...) the distance to the reference went from 3.95 to
1.45 dB on average and every length error to 0; six pairs (NE KE OW, NO
KO OW, the PO pairs, EH Slow TT IY, IY TT AW) stay 2.2-4.5 dB off, each
of their halves at its noise floor. Read-ahead items went from 1.0-4.0 dB
(lengths up to 100 ms off) to 0.5-2.0 dB.

Departures from `sjeng.py` / `sjfx.py`, all in the
specification: the voice's place for the next sound is the last
segment's end frame as planned (the planner runs ahead of the voice);
glides interpolate by t (Q16, one division a segment for its reciprocal)
rather than step; the swept noise band's coefficients are computed when
the sweep moves to another of its 33 points; the high pass and low pass
are set to 0 within 64 of it when the voice is silent (flooring would
leave them short, and the core's save waits for a silent voice).

Speed: speech about 230 instructions a chip sample, the heaviest effects
about 400, of 446. A segment's start takes up to about 1,600, which the
16-sample output FIFO covers.

**Checks.**

- **The program against its specification** (`voxeng.py` against
  `voxc.py`'s Python mode): all 72 allophones, 55 effects and 16 phrases
  and the 42 join items, bytes fed as a game sends them: every sample
  equal, no tick without a sample, the planner never late.
- **Bytes as games send them** (`voxc.run_python(..., arrive=)`): the
  phrases fed one byte a frame and at the serial line's speed decide every
  join as they do fed at once, but the first sound's (its next byte has
  not come when it starts, as in the library).
- **The RTL against the emulator** (`sim/atarivox/run.sh`): the
  allophones, the effects, speed and bend, serial control (`scp.txt`;
  `serial2.txt`: Pitch 92, code 27, Reset between sounds, `\V`, a volume
  written, hold, R in a phrase, W, a 92 after each command with a value),
  Star Raiders' opening (`+ms=4000`: it pauses 2 s), the title-like phrase
  and the join items (`joins.txt`): every sample equal at the same clock,
  no tick missed, and the receiver's bytes and serial control equal to
  `vox_check.py`'s model of the library's.

## Tools

- `tools/atarivox/score_vs_ref.py RENDERER...` (engine, sjsynth, port,
  portx, fx, eng, ref:MASK, seed:N; `--against R` scores against another
  renderer): the scores above; `tools/atarivox/vox_rom2.py` prints the data
  ROM's layout; `tools/atarivox/sjeng.py [--trace] OUT.wav CODES...` renders
  through the engine's specification at 16,052 Hz; `tools/atarivox/sjport.py OUT.wav CODES...`
  (`--trace`: each sound's plan as played); `speakjet_ref/build/dump_plans
  CODES...`: the reference's plans for the same phrase, to compare.
- `tools/atarivox/voxc.py OUT.wav CODES...`: the program run as Python,
  the specification (16,052 Hz); `--asm OUT.s` the compiled program.
- `tools/atarivox/sjhw.py OUT.wav CODES...` or `--log tb.log`: the same
  codes through the compiled program in the emulator, as the FPGA plays
  them (16,052 Hz). `--build DIR` writes the engine's ROM images
  (`src/fpga/core/atarivox/vox_*rom.{hex,mif}`); rerun it after changing
  `voxsrc.py`, `voxc.py` or `vox_rom2.py`.
- `sim/atarivox/run.sh BYTES` (hex bytes, `gap MS`): the unit test, RTL
  against the emulator. The byte files are in `sim/atarivox/`; the
  title-like phrase comes from `python3 sim/atarivox/make_phrase.py >
  phrase.txt` (run it with `+ms=2000`, to its end). `tb_load +voxpcm` writes the voice inside the whole
  core to `vox.pcm`.

- `tools/atarivox/sjsynth.py OUT.wav CODES...` or `--log tb.log`: renders
  SpeakJet codes to an 8,192 Hz WAV through a model of the manual's
  synthesizer and our tables. Phoneme formants are textbook values for
  English; effects other than DTMF are rough. It is a starting point for
  tuning, not the chip's voice.
- `sim/vox_test.py > vox_test.bin`: a 4 KiB 2600 cartridge. Select steps
  through eight phrases (each with its own background colour), fire speaks
  the current one: Hello world; one to five; Ready; pitch steps; speed and
  bend; all 72 allophones; DTMF; all effects. `--list` prints the codes.
