#!/bin/bash
# Fetch and build the reference renderer: Andrew Davie's SpeakJet library
# (https://github.com/andrew-davie/SpeakJet, MIT licence), measured from two
# real AtariVoxes, at the commit in UPSTREAM_COMMIT, into src/ (not
# committed: its sources stay in their own repository). It is what
# score_vs_ref.py scores our voice against.
#   build/sjwav        the library as released
#   build/sjwav_audit  with its audit switches (SJ_AUDIT_OFF=mask turns rules
#                      off), for measuring what a rule is worth
#   build/dump_plans   dump_plans.c (ours) built against it
#   ../sj_plans.json   every sound's plan (dump_plans.c), for sjport.py and
#                      the engine's ROM
set -e
cd "$(dirname "$0")"
COMMIT=$(cut -d' ' -f1 UPSTREAM_COMMIT)
if [ "$(git -C src rev-parse HEAD 2>/dev/null)" != "$COMMIT" ]; then
	rm -rf src
	git init -q src
	git -C src fetch -q --depth 1 https://github.com/andrew-davie/SpeakJet "$COMMIT"
	git -C src checkout -q FETCH_HEAD
fi
mkdir -p build
F="-std=c99 -O2 -ffp-contract=off -w -Isrc"
cc $F -c src/speakjet.c -o build/sj.o
cc $F src/tools/sjwav.c src/tools/render.c build/sj.o -lm -o build/sjwav
cc $F -DSJ_AUDIT -c src/speakjet.c -o build/sj_audit.o
cc $F src/tools/sjwav.c src/tools/render.c build/sj_audit.o -lm -o build/sjwav_audit
cc $F -DSJ_AUDIT dump_plans.c -lm -o build/dump_plans
build/dump_plans > ../sj_plans.json
echo "built $(pwd)/build: sjwav, sjwav_audit, dump_plans; ../sj_plans.json (${COMMIT:0:12})"
