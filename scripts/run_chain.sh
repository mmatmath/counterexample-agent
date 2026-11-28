#!/bin/bash
# Detached overnight chain: finish the model pull (resumable), warm it up, then run the benchmarks.
cd ~/hack
LOG=~/hack/runs/chain.log
echo "$(date) chain start" >> $LOG
until curl -s -m 14400 http://127.0.0.1:11434/api/pull -d '{"model":"qwen3-coder:30b","stream":false}' | tee -a $LOG | grep -q '"status":"success"'; do
  echo "$(date) pull not finished, retry in 60 s" >> $LOG; sleep 60
done
echo "$(date) model ready" >> $LOG
T0=$(date +%s)
curl -s -m 900 http://127.0.0.1:11434/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-coder:30b","messages":[{"role":"user","content":"Write a Python function that checks if a number is prime. Code only."}],"max_tokens":300}' \
  > runs/bench_warmup.json
echo "$(date) warmup $(( $(date +%s) - T0 )) s: $(head -c 300 runs/bench_warmup.json)" >> $LOG
# 1) hard set (the metric that matters), 2) full set
until [ -f ~/hack/bench_hard_judges/manifest.json ]; do sleep 30; done
BENCH_DIR=bench_hard BENCH_JUDGES=bench_hard_judges HB_ROLES=corpus,cov,tle,probe,lens \
  bash hackbot/scripts/run_bench.sh bq_hard 1-40 >> $LOG 2>&1
echo "$(date) hard set done" >> $LOG
BENCH_DIR=bench BENCH_JUDGES=bench_judges HB_ROLES=corpus,cov,tle,probe,lens \
  bash hackbot/scripts/run_bench.sh bq_all 1-40 >> $LOG 2>&1
echo "$(date) chain done" >> $LOG
