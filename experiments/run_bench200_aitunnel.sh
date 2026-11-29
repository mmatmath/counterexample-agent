#!/bin/bash
# bench200 with the current version (all roles), Qwen3-Coder-Next via AITunnel, two halves with a balance guard.
cd ~/hack
K=$(cat ~/hack/.secrets/aitunnel.key)
LOG=~/hack/runs/b200.log
bal() { curl -s -m 20 https://api.aitunnel.ru/v1/aitunnel/balance -H "Authorization: Bearer $K" | python3 -c "import json,sys; print(json.load(sys.stdin)['balance'])" 2>/dev/null || echo 0; }
export BENCH_API=https://api.aitunnel.ru BENCH_KEY=$K BENCH_MODEL=qwen3-coder-next
export BENCH_DIR=bench200 BENCH_JUDGES=bench200_judges BENCH_PROCS=10 BENCH_WORKERS=3 HB_LLM_PARALLEL=3
echo "$(date) start, balance $(bal)" >> $LOG
# guard: stop everything if the balance gets low
( while true; do b=$(bal); if python3 -c "import sys; sys.exit(0 if float('$b') < 15 else 1)"; then
    echo "$(date) balance $b < 15: stopping" >> $LOG; pkill -f "run_bench.sh b200_"; pkill -f "run.py hunt --tasks bench200"; break; fi
    sleep 120; done ) &
GUARD=$!
for R in "1-100" "101-200"; do
  echo "$(date) half $R start, balance $(bal)" >> $LOG
  bash hackbot/scripts/run_bench.sh b200_${R%-*} $R >> $LOG 2>&1
  echo "$(date) half $R done, balance $(bal)" >> $LOG
done
kill $GUARD 2>/dev/null
BENCH_RANGE=1-200 /usr/bin/python3 -I hackbot/tools/bench_eval.py bench200 bench200_judges $(ls -d runs/b200_*/out*) \
  > runs/b200_eval_all.txt 2>&1
echo "$(date) all done, balance $(bal)" >> $LOG
tail -8 runs/b200_eval_all.txt >> $LOG
