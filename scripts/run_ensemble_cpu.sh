#!/bin/bash
# One run, empty state, final code, CPU phase only, ensemble of 2 independent Qwen generators per task.
cd ~/hack
export HB_PROBLEMS_JSON=$HOME/hack/client/problems.json
export HB_STRESS_SECONDS=90 HB_RAW_SECONDS=60 HB_MAX_SECONDS=60
T0=$(date +%s)
for g in "1,2,3,4:A" "5,6,7:B" "8,9,10:C"; do
  ONLY=${g%%:*}; O=out${g##*:}
  ( /usr/bin/python3 -I hackbot/run.py hunt --tasks problems --work-dir runs/ens/work --out-dir runs/ens/$O --only $ONLY --no-llm --workers 10 \
      >> runs/ens/console_$O.log 2>&1
    /usr/bin/python3 -I hackbot/run.py verify --tasks problems --work-dir runs/ens/work --out-dir runs/ens/$O >> runs/ens/console_$O.log 2>&1 ) &
done
wait
echo "wall: $(( $(date +%s) - T0 )) s"
grep -h "alive after\|verified" runs/ens/console_out*.log
python3 ~/hack/hackbot/tools/final_submit.py runs/ens/final runs/ens/outA runs/ens/outB runs/ens/outC --dry | grep -E "tests \(|TLE-candidate|no test"
