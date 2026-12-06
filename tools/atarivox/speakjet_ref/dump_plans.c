/* dump_plans: every SpeakJet sound's plan, as the reference library makes it
 * for the sound played alone at the default controls: its segments (length
 * in ticks, the frames it moves from and to, voicing, flags, pulse offsets,
 * level ramp, gate) and the sound's own parameters (attack, release, onset,
 * noise high pass, the low pulse, an effect's burst, wobble, peaking filters
 * and so on). JSON on stdout. Also a Repeat copy's plan for each allophone
 * ("copy"). vox_rom.py turns these into the engine's sound records
 * (docs/ATARIVOX.md, "The port").
 *
 *   cc -std=c99 -O2 -w -DSJ_AUDIT dump_plans.c -lm -o build/dump_plans
 *   SJ_AUDIT_OFF=<mask> build/dump_plans > plans.json
 *
 * It includes the reference's speakjet.c to reach its internals; it changes
 * nothing in it. MIT licence, as the rest of the Pocket port's own code. */
#include <stdio.h>
#include "src/speakjet.c"

static void pf(const char *k, double v, int last) { printf("\"%s\": %.9g%s", k, v, last ? "" : ", "); }

static void frame_out(const frame *f) {
  printf("{\"f\": [");
  for (int k = 0; k < NTONE; k++) printf("%.6g%s", f->f[k], k < NTONE - 1 ? ", " : "");
  printf("], \"a\": [");
  for (int k = 0; k < NTONE; k++) printf("%.6g%s", f->a[k], k < NTONE - 1 ? ", " : "");
  printf("], \"lv\": %.9g, \"nf\": %.6g, \"nw\": %.6g, \"na\": %.6g}", f->lv, f->nf, f->nw, f->na);
}

static void plan_out(const sj_chip *sj) {
  printf("{\"segments\": [");
  for (int i = 0; i < sj->nseg; i++) {
    const segment *s = &sj->seg[i];
    printf("%s\n   {\"ticks\": %d, \"voiced\": %d, \"gate\": %d, \"flags\": %d, \"pa\": %.6g, \"pb\": %.6g, \"lr\": %.6g, \"from\": ",
           i ? "," : "", s->ticks, s->voiced, s->gate, s->flags, s->pa, s->pb, s->lr);
    frame_out(&s->from);
    printf(", \"to\": ");
    frame_out(&s->to);
    printf("}");
  }
  printf("],\n  ");
  pf("effect", sj->effect, 0); pf("attack", sj->attack, 0); pf("release", sj->release, 0);
  pf("onset", sj->onset, 0); pf("onset_from", sj->onset_from, 0); pf("onset_gain", sj->onset_gain, 0);
  pf("release_gain", sj->release_gain, 0); pf("attack_from", sj->attack_from, 0); pf("pon", sj->pon, 0);
  pf("wfloor", sj->wfloor, 0); pf("thump", sj->thump, 0); pf("thk", sj->thk, 0); pf("nhk", sj->nhk, 0);
  pf("ndk", sj->ndk, 0); pf("lpa", sj->lpa, 0); pf("lpr", sj->lpr, 0); pf("lpc", sj->lpc, 0); pf("lps", sj->lps, 0);
  pf("lpcr", sj->lpcr, 0); pf("lpsr", sj->lpsr, 0); pf("lpt", sj->lpt, 0);
  pf("fxburst", sj->fxburst, 0); pf("fxbk", sj->fxbk, 0); pf("fxbms", sj->fxbms, 0); pf("fxhpk", sj->fxhpk, 0);
  pf("bscale", sj->bscale, 0); pf("wobr", sj->wobr, 0); pf("wobd", sj->wobd, 0); pf("aplain", sj->aplain, 0);
  pf("vafter", sj->vafter, 0); pf("neq", sj->neq, 0);
  printf("\"eq\": [");
  for (int k = 0; k < sj->neq; k++)
    printf("%s[%.9g, %.9g, %.9g, %.9g, %.9g]", k ? ", " : "", sj->eqc[k][0], sj->eqc[k][1], sj->eqc[k][2], sj->eqc[k][3], sj->eqc[k][4]);
  printf("]}");
}

/* trace mode (codes as arguments): play them as a phrase and print each sound's plan as the reference starts it, in
 * context: code, the segments' ticks and voicing, attack and release. For comparing the port's run-time planning */
static int trace(int argc, char **argv) {
  sj_chip *sj = sj_new();
  for (int i = 1; i < argc; i++)
    sj_write_byte(sj, (uint8_t)strtol(argv[i], NULL, 0));
  for (long t = 0; t < 8026L * 30 && (sj->count > 0 || sj->sounding); t++) {
    if (!sj->sounding) {
      const int code = sj->count > 0 ? peek(sj, 0) : -1;
      next_command(sj);
      if (sj->sounding) {
        printf("%ld %d %s total %d attack %d release %d copies %d:", t, code, code >= 128 ? sj_sound_name((uint8_t)code) : "pause",
               sj->stotal, sj->attack, sj->release, sj->copies);
        for (int k = 0; k < sj->nseg; k++)
          printf(" %d%s", sj->seg[k].ticks, sj->seg[k].voiced ? "v" : "");
        printf("\n");
      }
    }
    tick(sj);
  }
  return 0;
}

/* a fresh chip that has just played the codes before (0-2 of them) and is about to start code: its plan in that
 * context (the sound after them is planned as the last sound, nothing after it) */
static sj_chip *in_context(const int *before, int nb, int code) {
  sj_chip *sj = sj_new();
  for (int i = 0; i < nb; i++)
    sj_write_byte(sj, (uint8_t)before[i]);
  sj_write_byte(sj, (uint8_t)code);
  for (long t = 0; t < 8026L * 10; t++) {
    if (!sj->sounding) {
      if (sj->count == 1 || (sj->count > 0 && peek(sj, 0) == code && sj->count == 1)) {
        next_command(sj);
        return sj;
      }
      next_command(sj);
    }
    tick(sj);
  }
  return sj;
}

int main(int argc, char **argv) {
  if (argc > 1)
    return trace(argc, argv);
  /* the contexts: solo (from power-on), after a pause (AX P4: a sound first, which clears the power-on state), after a voiced sound joined (AX), after an unvoiced one (SE) */
  static const int ctx_before[4][2] = {{0, 0}, {133, 4}, {133, 0}, {187, 0}};
  static const int ctx_n[4] = {0, 2, 1, 1};
  static const char *const ctx_name[4] = {"plan", "after_pause", "after_voiced", "after_unvoiced"};
  printf("{\"commit\": \"see UPSTREAM_COMMIT\", \"rate\": %.1f, \"sounds\": {", RATE);
  for (int code = 128; code <= 254; code++) {
    for (int c = 1; c < 4 && code <= 199; c++) {
      /* never a sound after itself (that plays as a Repeat copy): HE in place of SE before SE */
      int before[2] = {ctx_before[c][0], ctx_before[c][1]};
      if (ctx_n[c] == 1 && before[0] == code)
        before[0] = 183;
      sj_chip *x = in_context(before, ctx_n[c], code);
      printf("%s\n \"%s_%d\": {\"plan\": ", code > 128 || c > 1 ? "," : "", ctx_name[c], code);
      plan_out(x);
      printf("}");
      sj_free(x);
    }
    sj_chip *sj = sj_new();
    sj_write_byte(sj, (uint8_t)code);
    next_command(sj);
    printf(",\n \"%d\": {\"name\": \"%s\", \"plan\": ", code, sj_sound_name((uint8_t)code));
    plan_out(sj);
    if (code <= 199) {
      /* a Repeat copy: the plan after the first play (copy_segments) */
      copy_segments(sj, &allophones[code - 128], false);
      printf(",\n  \"copy\": ");
      plan_out(sj);
      printf(", \"kind\": %d, \"ms\": %d, \"cp\": %d", allophones[code - 128].kind, allophones[code - 128].ms, allophones[code - 128].cp);
    }
    printf("}");
    sj_free(sj);
  }
  printf("\n}}\n");
  return 0;
}
