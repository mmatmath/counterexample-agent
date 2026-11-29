#!/bin/bash
# Run the agent on the CodeContests benchmark (tools/make_bench.py) with any OpenAI-compatible model,
# then evaluate every hack with hidden judges (tools/bench_eval.py).
# usage: scripts/run_bench.sh RUN_NAME [TASKS e.g. 1-20]     env: BENCH_MODEL, BENCH_API, BENCH_KEY, HB_ROLES, ...
set -u
cd "${HACK_ROOT:-$HOME/hack}"
R=$1; RANGE=${2:-1-40}
export HB_API_BASE=${BENCH_API:-http://127.0.0.1:11434}
export HB_MODEL=${BENCH_MODEL:-qwen3-coder:30b}
export HB_KEY=${BENCH_KEY:-ollama}
export HB_LLM_PARALLEL=${HB_LLM_PARALLEL:-1}
export HB_STRESS_SECONDS=${HB_STRESS_SECONDS:-60} HB_RAW_SECONDS=${HB_RAW_SECONDS:-40} HB_MAX_SECONDS=${HB_MAX_SECONDS:-30}
export HB_ROLES=${HB_ROLES:-corpus,static,cov,smut,agent,tle,worst,probe,lens,diverge,analyst}
export HB_SOL_TOKENS=${HB_SOL_TOKENS:-80000}
unset HB_PROBLEMS_JSON
LO=${RANGE%-*}; HI=${RANGE#*-}
P=${BENCH_PROCS:-4}
mkdir -p runs/$R
T0=$(date +%s)
for p in $(seq 0 $((P - 1))); do
  ONLY=$(seq $LO $HI | awk -v p=$p -v P=$P '(NR - 1) % P == p' | paste -sd,)
  ( /usr/bin/python3 -I hackbot/run.py hunt --tasks ${BENCH_DIR:-bench} --work-dir runs/$R/work --out-dir runs/$R/out$p --only $ONLY \
        --workers ${BENCH_WORKERS:-6} >> runs/$R/console_$p.log 2>&1
    /usr/bin/python3 -I hackbot/run.py verify --tasks ${BENCH_DIR:-bench} --work-dir runs/$R/work --out-dir runs/$R/out$p \
        >> runs/$R/console_$p.log 2>&1
    echo "PROCESS_DONE $p" >> runs/$R/console_$p.log ) &
done
wait
echo "wall: $(( $(date +%s) - T0 )) s" | tee runs/$R/wall.txt
BENCH_RANGE=$RANGE /usr/bin/python3 -I hackbot/tools/bench_eval.py ${BENCH_DIR:-bench} ${BENCH_JUDGES:-bench_judges} $(ls -d runs/$R/out*) | tee runs/$R/eval.txt
