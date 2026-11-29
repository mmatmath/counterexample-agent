#!/usr/bin/env bash
# Run from any directory: scripts/run_bench.sh RUN_NAME [FIRST-LAST]
# HACK_ROOT is the base for relative data/output paths (default: this checkout).
# BENCH_DIR=bench, BENCH_JUDGES=bench_judges, BENCH_RUN_DIR=runs/RUN_NAME.
# BENCH_API, BENCH_MODEL, BENCH_KEY select the model; HB_ROLES overrides the configured roles.
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
if (( $# < 1 || $# > 2 )); then
  echo "usage: $0 RUN_NAME [FIRST-LAST]" >&2
  exit 2
fi
name=$1
range=${2:-1-40}
if [[ ! "$range" =~ ^([0-9]+)(-([0-9]+))?$ ]]; then
  echo "invalid task range: $range" >&2
  exit 2
fi
lo=$((10#${BASH_REMATCH[1]}))
hi=$((10#${BASH_REMATCH[3]:-${BASH_REMATCH[1]}}))
workers=${BENCH_PROCS:-4}
if [[ ! "$workers" =~ ^[1-9][0-9]*$ ]] || (( hi < lo )); then
  echo "expected a positive BENCH_PROCS and an ascending range, got $workers and $range" >&2
  exit 2
fi
count=$((hi - lo + 1))
(( workers <= count )) || workers=$count

cd -- "${HACK_ROOT:-$repo}"
tasks=${BENCH_DIR:-bench}
judges=${BENCH_JUDGES:-bench_judges}
run_dir=${BENCH_RUN_DIR:-runs/$name}
[[ -d "$tasks" ]] || { echo "benchmark tasks not found: $PWD ($tasks)" >&2; exit 1; }
[[ -f "$judges/manifest.json" ]] || { echo "benchmark manifest not found: $judges/manifest.json" >&2; exit 1; }
mkdir -p -- "$run_dir/evaluation"

export HB_API_BASE=${BENCH_API:-http://127.0.0.1:11434}
export HB_MODEL=${BENCH_MODEL:-qwen3-coder:30b}
export HB_KEY=${BENCH_KEY:-ollama}
export HB_LLM_PARALLEL=${HB_LLM_PARALLEL:-1}
export HB_STRESS_SECONDS=${HB_STRESS_SECONDS:-60} HB_RAW_SECONDS=${HB_RAW_SECONDS:-40} HB_MAX_SECONDS=${HB_MAX_SECONDS:-30}
export HB_SOL_TOKENS=${HB_SOL_TOKENS:-80000}
unset HB_PROBLEMS_JSON
started=$(date +%s)
pids=()
outputs=()
for (( shard=0; shard<workers; shard++ )); do
  ids=()
  for (( task=lo+shard; task<=hi; task+=workers )); do ids+=("$task"); done
  only=$(IFS=,; echo "${ids[*]}")
  out="$run_dir/out$shard"
  outputs+=("$out")
  (
    python3 -I "$repo/run.py" hunt --tasks "$tasks" --work-dir "$run_dir/work" --out-dir "$out" \
      --only "$only" --workers "${BENCH_WORKERS:-6}"
    python3 -I "$repo/run.py" verify --tasks "$tasks" --work-dir "$run_dir/work" --out-dir "$out"
    echo "PROCESS_DONE $shard"
  ) >> "$run_dir/console_$shard.log" 2>&1 &
  pids+=("$!")
done
failed=0
for pid in "${pids[@]}"; do wait "$pid" || failed=1; done
echo "wall: $(( $(date +%s) - started )) s" | tee "$run_dir/wall.txt"
if (( failed )); then
  echo "A benchmark worker failed. See $run_dir/console_*.log" >&2
  exit 1
fi

BENCH_RANGE="$lo-$hi" python3 -I "$repo/tools/bench_eval.py" "$tasks" "$judges" \
  "$run_dir/evaluation" "${outputs[@]}" | tee "$run_dir/eval.txt"
