#!/bin/bash
# usage: ./run_hc.sh RUN_NAME [extra run.py hunt flags]   -- run on the CONTEST model (team quota!)
cd "${HACK_ROOT:-$HOME/hack}"
NAME=$1; shift
export HB_KEY=${HB_KEY:-$(cat "${HACK_ROOT:-$HOME/hack}/client/.secrets/participant.token")}
export HB_API_BASE=https://hack-contest.hse-hack-club.ru
export HB_MODEL=Qwen/Qwen3-Coder-Next
export HB_PROBLEMS_JSON=${HACK_ROOT:-$HOME/hack}/client/problems.json
export HB_LLM_PARALLEL=${HB_LLM_PARALLEL:-3}
mkdir -p runs/$NAME
/usr/bin/python3 -I hackbot/run.py hunt --tasks problems --work-dir runs/$NAME/work --out-dir runs/$NAME/out "$@" >> runs/$NAME/console.log 2>&1 || true
/usr/bin/python3 -I hackbot/run.py report --work-dir runs/$NAME/work --out-dir runs/$NAME/out >> runs/$NAME/console.log 2>&1
grep -E "TL=|\[\+\]|alive after|LLM hunt|done in|hacks:|by |tokens|not hacked|failed|exhausted" runs/$NAME/console.log | tail -60
