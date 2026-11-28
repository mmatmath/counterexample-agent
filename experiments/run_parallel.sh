#!/bin/bash
cd ~/hack
pkill -f "run.py hunt --tasks problems" ; sleep 2
cd hackbot && git add -A && git -c user.name=VermennikovMV -c user.email=174882820+VermennikovMV@users.noreply.github.com commit -q -m "boundary-length fuzzing: take length bounds from the statement text instead of fixed constants; merge_runs tool

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"; cd ..
export HB_KEY=$(cat ~/hack/client/.secrets/participant.token)
export HB_API_BASE=https://hack-contest.hse-hack-club.ru
export HB_MODEL=Qwen/Qwen3-Coder-Next
export HB_PROBLEMS_JSON=$HOME/hack/client/problems.json
launch() {
  local R=$1 T=$2 O=$3 ONLY=$4 W=$5 P=$6
  ( export HB_LLM_PARALLEL=$P HB_STRESS_SECONDS=$7 HB_RAW_SECONDS=$8 HB_MAX_SECONDS=$9
    /usr/bin/python3 -I hackbot/run.py hunt --tasks $T --work-dir runs/$R/work --out-dir runs/$R/$O --only $ONLY --workers $W \
      >> runs/$R/console_$O.log 2>&1
    /usr/bin/python3 -I hackbot/run.py verify --tasks $T --work-dir runs/$R/work --out-dir runs/$R/$O >> runs/$R/console_$O.log 2>&1
    echo "PROCESS_DONE $O" >> runs/$R/console_$O.log ) &
}
rm -rf runs/qwen50/out2 runs/qwen50/out2B runs/qwen50/out2C
launch qwen50 problems out2  1,2,3,4 8 2 60 40 40
launch qwen50 problems out2B 5,6,7   8 2 60 40 40
launch qwen50 problems out2C 8,9,10  8 2 60 40 40
sleep 3; pgrep -af "run.py hunt"; git -C hackbot log --oneline | head -2
