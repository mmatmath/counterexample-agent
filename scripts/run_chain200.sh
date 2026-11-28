#!/bin/bash
# bench200 in chunks of 40 tasks (tasks are randomly shuffled at build time -> every chunk is a random sample).
# After each chunk: per-chunk and cumulative evaluation with hidden judges.
cd ~/hack
LOG=~/hack/runs/chain200.log
export HB_LLM_TIMEOUT=1800
export BENCH_DIR=bench200 BENCH_JUDGES=bench200_judges
export HB_ROLES=corpus,cov,tle,probe HB_SOL_TOKENS=12000 BENCH_PROCS=4 BENCH_WORKERS=6
echo "$(date) chain200 start" >> $LOG
for LO in 1 41 81 121 161; do
  HI=$((LO + 39))
  echo "$(date) chunk $LO-$HI start" >> $LOG
  bash hackbot/scripts/run_bench.sh bq200_$LO $LO-$HI >> $LOG 2>&1
  echo "$(date) chunk $LO-$HI done" >> $LOG
  DIRS=$(ls -d runs/bq200_*/out* 2>/dev/null)
  BENCH_RANGE=1-$HI /usr/bin/python3 -I hackbot/tools/bench_eval.py bench200 bench200_judges $DIRS \
    > runs/bq200_cumulative.txt 2>&1
  tail -5 runs/bq200_cumulative.txt >> $LOG
done
echo "$(date) chain200 done" >> $LOG
