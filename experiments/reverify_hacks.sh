#!/bin/bash
cd ~/hack
rm -rf runs/reverify; mkdir -p runs/reverify
export HB_PROBLEMS_JSON=$HOME/hack/client/problems.json
for d in runs/slice_base/out*; do
  n=$(basename $d); cp -r $d runs/reverify/slice_$n
  ( /usr/bin/python3 -I hackbot/run.py verify --tasks bench_slice --work-dir runs/slice_base/work --out-dir runs/reverify/slice_$n \
      2>&1 | grep -E "BAD|verified" ) &
done
for d in /mnt/c/hbtest/run/out_*; do
  n=$(basename $d); cp -r $d runs/reverify/contest_$n
  ( /usr/bin/python3 -I hackbot/run.py verify --tasks problems --work-dir /mnt/c/hbtest/run/work --out-dir runs/reverify/contest_$n \
      2>&1 | grep -E "BAD|verified" ) &
done
wait
