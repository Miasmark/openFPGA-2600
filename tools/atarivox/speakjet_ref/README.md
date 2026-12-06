# SpeakJet reference

Andrew Davie's emulation of the Magnevation SpeakJet, the AtariVox's speech
chip (<https://github.com/andrew-davie/SpeakJet>, MIT licence). Its sounds,
timing and controls are measured from recordings of two real AtariVoxes;
its README scores every allophone at about the distance between two real
recordings of the chip.

Nothing of it is committed here. `build.sh` fetches it at the commit in
`UPSTREAM_COMMIT` into `src/` and builds, in `build/`:

- `sjwav`, which renders SpeakJet codes to a WAV file, and `sjwav_audit`,
  the same with the library's rule switches (`SJ_AUDIT_OFF`);
- `dump_plans` (`dump_plans.c`, ours, MIT), which writes `../sj_plans.json`:
  every sound's plan as the library makes it, alone and after a pause, a
  voiced sound and an unvoiced one (`dump_plans CODES...` traces a phrase's
  plans instead).

`../score_vs_ref.py` scores our voice against `sjwav`; `../sjport.py`, the
port of its model into the engine's shape, plays `sj_plans.json`
(`docs/ATARIVOX.md`, "The port").
