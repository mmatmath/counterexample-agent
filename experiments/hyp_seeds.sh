#!/bin/bash
# Repeat the two cheap arms (H1b coverage, H4 static) with new RNG seeds on the same pool U and the same start
# state. A guard stops everything as soon as a real contest run (start.sh / run.py hunt outside runs/hyp_*) appears.
cd ~/hack
H=hackbot/experiments/hyp.py
OUT=runs/hyp_summary_seeds.txt
LOG=runs/hyp_seeds.log
: > $OUT
echo "$(date +%T) seeds chain start" > $LOG

guard() {
  while true; do
    if pgrep -f "start\.sh" > /dev/null || ps -eo args | grep "run.py hunt" | grep -v "runs/hyp_" | grep -qv grep; then
      echo "$(date +%T) GUARD: a contest run appeared, stopping the experiment" >> $LOG
      pkill -f "experiments/hyp.py"; pkill -f "runs/hyp_.*_s[0-9]"; pkill -f hyp_seeds.sh
      exit 0
    fi
    sleep 5
  done
}
guard &
GUARD=$!

arm() { echo "$(date +%T) start $1" >> $LOG; env "${@:3}" python3 -I $H "$1" "$2" 240 >> $OUT 2>> $LOG; echo "$(date +%T) done $1" >> $LOG; }
for s in 1 2 3; do
  arm H1b_cov_s$s "cov" HB_RAW_SECONDS=240 HB_SEED=$s & P1=$!
  arm H4_static_s$s "static" HB_RAW_SECONDS=60 HB_SEED=$s & P2=$!
  wait $P1 $P2
done
kill $GUARD
echo "$(date +%T) seeds chain done" >> $LOG
