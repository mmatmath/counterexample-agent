#!/bin/bash
# A/B for coverage-guided fuzzing: same Qwen tools as abA/abB (qwen50, one generator), empty state, CPU only.
cd ~/hack
grep -n 'inp.endswith(b"' hackbot/hb/roles.py | head -3
export HB_PROBLEMS_JSON=$HOME/hack/client/problems.json
export HB_STRESS_SECONDS=90 HB_RAW_SECONDS=60 HB_MAX_SECONDS=60
rm -rf runs/abC; mkdir -p runs/abC/work
for t in 1 3 7; do
  mkdir -p runs/abC/work/task_$t
  for f in spec.json validator.py gen.py checker.py; do
    [ -f runs/qwen50/work/task_$t/$f ] && cp runs/qwen50/work/task_$t/$f runs/abC/work/task_$t/
  done
done
for t in 1 3 7; do
  ( HB_ROLES=corpus,cov,tle /usr/bin/python3 -I hackbot/run.py hunt --tasks problems --work-dir runs/abC/work \
      --out-dir runs/abC/out$t --only $t --no-llm --workers 8 >> runs/abC/console_$t.log 2>&1 ) &
done
wait
grep -h "\[+\]\|alive after\|broken by role\|Traceback\|Error" runs/abC/console_*.log
python3 - <<'EOF'
import json, glob
for f in sorted(glob.glob("/home/misha/hack/runs/abC/out*/log.jsonl")):
    for l in open(f):
        e = json.loads(l)
        if e.get("role") == "cov":
            print({k: e[k] for k in ("task", "sol", "features", "queue", "execs", "invalid", "new_cov", "hacked")})
EOF
