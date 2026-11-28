#!/bin/bash
# A/B: shared corpus. Same Qwen tools (qwen50: one generator per task), empty state, CPU only, equal time.
cd ~/hack
export HB_PROBLEMS_JSON=$HOME/hack/client/problems.json
export HB_STRESS_SECONDS=90 HB_RAW_SECONDS=60 HB_MAX_SECONDS=60
rm -rf runs/abA runs/abB
for V in A B; do
  mkdir -p runs/ab$V/work
  for t in $(seq 1 10); do
    mkdir -p runs/ab$V/work/task_$t
    for f in spec.json validator.py gen.py checker.py; do
      [ -f runs/qwen50/work/task_$t/$f ] && cp runs/qwen50/work/task_$t/$f runs/ab$V/work/task_$t/
    done
  done
done
T0=$(date +%s)
for V in A B; do
  if [ $V = A ]; then CORP=0; ROLES=tle; else CORP=1; ROLES=corpus,tle; fi
  for g in "1,2,3,4:1" "5,6,7:2" "8,9,10:3"; do
    ONLY=${g%%:*}; O=out${g##*:}
    ( HB_CORPUS=$CORP HB_ROLES=$ROLES /usr/bin/python3 -I hackbot/run.py hunt --tasks problems --work-dir runs/ab$V/work \
        --out-dir runs/ab$V/$O --only $ONLY --no-llm --workers 5 >> runs/ab$V/console_$O.log 2>&1
      /usr/bin/python3 -I hackbot/run.py verify --tasks problems --work-dir runs/ab$V/work --out-dir runs/ab$V/$O \
        >> runs/ab$V/console_$O.log 2>&1 ) &
  done
done
wait
echo "wall: $(( $(date +%s) - T0 )) s"
for V in A B; do
  echo "=== $V"
  python3 hackbot/tools/final_submit.py runs/ab$V/final runs/ab$V/out1 runs/ab$V/out2 runs/ab$V/out3 --dry | grep -E "tests \(|no test|TLE-candidate"
  grep -h "broken by role\|via corpus" runs/ab$V/console_out*.log
done
