#!/bin/bash
# Final code, CPU phase only, on the tools Qwen wrote in the earlier run roles2 (task 1, 3, 7).
# They pass every self-check of the final version (validator negatives, checker probes 1.00).
cd ~/hack
export HB_PROBLEMS_JSON=$HOME/hack/client/problems.json
for t in 1 3 7; do
  W=runs/qwen50/workR$t; rm -rf $W runs/qwen50/outR$t; mkdir -p $W/task_$t
  for f in spec.json validator.py gen.py checker.py; do
    [ -f runs/roles2/work/task_$t/$f ] && cp runs/roles2/work/task_$t/$f $W/task_$t/
  done
  ls $W/task_$t
  ( HB_STRESS_SECONDS=90 HB_RAW_SECONDS=60 HB_MAX_SECONDS=40 \
    /usr/bin/python3 -I hackbot/run.py hunt --tasks problems --work-dir $W --out-dir runs/qwen50/outR$t --only $t --no-llm --workers 8 \
      >> runs/qwen50/console_outR$t.log 2>&1
    /usr/bin/python3 -I hackbot/run.py verify --tasks problems --work-dir $W --out-dir runs/qwen50/outR$t >> runs/qwen50/console_outR$t.log 2>&1
    echo "PROCESS_DONE outR$t" >> runs/qwen50/console_outR$t.log ) &
done
wait
grep -hE "\[\+\]|alive|verified" runs/qwen50/console_outR*.log
