#!/bin/bash
# Generalisation check: 50 untouched bench200 tasks (101-150) with the FINAL configuration, from scratch.
cd ~/hack
K=$(cat ~/hack/.secrets/aitunnel.key)
LOG=~/hack/runs/fresh50.log
bal() { curl -s -m 20 https://api.aitunnel.ru/v1/aitunnel/balance -H "Authorization: Bearer $K" | python3 -c "import json,sys; print(json.load(sys.stdin)['balance'])" 2>/dev/null || echo 0; }
export BENCH_API=https://api.aitunnel.ru BENCH_KEY=$K BENCH_MODEL=qwen3-coder-next
export BENCH_DIR=bench200 BENCH_JUDGES=bench200_judges BENCH_PROCS=10 BENCH_WORKERS=3 HB_LLM_PARALLEL=3
echo "$(date) start, balance $(bal)" >> $LOG
( while true; do b=$(bal); if python3 -c "import sys; sys.exit(0 if float('$b') < 80 else 1)"; then
    echo "$(date) balance $b < 80: stopping the LLM phase" >> $LOG
    for p in $(pgrep -f "run.py hunt --tasks bench200"); do kill $p; done; break; fi; sleep 60; done ) &
GUARD=$!
rm -rf runs/fresh50
bash hackbot/scripts/run_bench.sh fresh50 101-150 >> $LOG 2>&1
kill $GUARD 2>/dev/null
# make sure every out dir is verified and evaluated even if the guard stopped some processes
for d in runs/fresh50/out*; do /usr/bin/python3 -I hackbot/run.py verify --tasks bench200 --work-dir runs/fresh50/work --out-dir $d > /dev/null 2>&1; done
BENCH_RANGE=101-150 /usr/bin/python3 -I hackbot/tools/bench_eval.py bench200 bench200_judges $(ls -d runs/fresh50/out*) > runs/fresh50/eval_final.txt 2>&1
echo "$(date) done, balance $(bal)" >> $LOG
tail -8 runs/fresh50/eval_final.txt >> $LOG
