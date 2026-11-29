#!/bin/bash
cd ~/hack
cp /mnt/c/Users/Миша/AppData/Local/Temp/claude/9519414f725d5b3e/7da15e67-935d-4ad4-8bbc-84f2bcab7de9/scratchpad/hyp.py hackbot/experiments/hyp.py
H=hackbot/experiments/hyp.py
OUT=runs/hyp_summary2.txt
: > $OUT
arm() { echo "$(date +%T) start $1" >> runs/hyp_chain.log; env "${@:3}" python3 -I $H "$1" "$2" 240 >> $OUT 2>> runs/hyp_chain.log; echo "$(date +%T) done $1" >> runs/hyp_chain.log; }
arm H1b_cov_fixed "cov" HB_RAW_SECONDS=240 &
arm COMBO_static_smut_agent "static,smut,agent" HB_RAW_SECONDS=60 &
wait
echo "$(date +%T) chain2 done" >> runs/hyp_chain.log
