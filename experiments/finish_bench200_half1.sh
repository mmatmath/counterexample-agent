#!/bin/bash
cd ~/hack
for p in $(pgrep -f "run200.sh"); do kill $p; done
for p in $(pgrep -f "run_bench.sh b200_"); do kill $p; done
for p in $(pgrep -f "hackbot/run.py"); do kill $p; done
sleep 2
echo "left: $(pgrep -f 'hackbot/run.py' | wc -l)"
rm -rf runs/b200_101
# which tasks of half 1 completed the whole hunt ("done in")?
grep -h "done in" runs/b200_1/console_*.log | head -12
echo "processes that finished hunt: $(grep -l 'done in' runs/b200_1/console_*.log | wc -l)/10"
# verify every out dir (CPU only, cached Qwen tools), then judge evaluation
for d in runs/b200_1/out*; do
  ( /usr/bin/python3 -I hackbot/run.py verify --tasks bench200 --work-dir runs/b200_1/work --out-dir $d 2>&1 | grep -E "verified|BAD" ) &
done
wait
BENCH_RANGE=1-100 /usr/bin/python3 -I hackbot/tools/bench_eval.py bench200 bench200_judges $(ls -d runs/b200_1/out*) > runs/b200_1/eval.txt 2>&1
tail -9 runs/b200_1/eval.txt
