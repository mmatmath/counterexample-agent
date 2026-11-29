#!/bin/bash
# Hypothesis arms on the unsolved pool U (two arms at a time), each with an identical start state.
cd ~/hack
cp /mnt/c/Users/Миша/AppData/Local/Temp/claude/9519414f725d5b3e/7da15e67-935d-4ad4-8bbc-84f2bcab7de9/scratchpad/hyp.py hackbot/experiments/hyp.py
H=hackbot/experiments/hyp.py
OUT=runs/hyp_summary.txt
: > $OUT
arm() { echo "$(date +%T) start $1" >> runs/hyp_chain.log; env "${@:3}" python3 -I $H "$1" "$2" 240 >> $OUT 2>> runs/hyp_chain.log; echo "$(date +%T) done $1" >> runs/hyp_chain.log; }
arm control "tle,worst,probe,lens,diverge,analyst" X=1 &
arm H1c_smut "smut" X=1 &
wait
arm H1a_struct "smut" HB_SMUT_COV=0 &
arm H1b_cov "cov" HB_RAW_SECONDS=240 &
wait
arm H3_agent "agent" X=1 &
arm H2_z3 "z3" HB_Z3_PYTHON=$HOME/hack/data/venv/bin/python &
wait
arm H4_static "static" HB_RAW_SECONDS=60 &
wait
echo "$(date +%T) all arms done" >> runs/hyp_chain.log
