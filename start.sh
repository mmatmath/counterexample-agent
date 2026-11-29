#!/usr/bin/env bash
# hackbot: one command for the jury.
#
#   export HB_KEY=<team key>                       # key of the contest model API
#   ./start.sh TASKS_DIR --client /path/to/client.py           # find counter-tests and submit them
#   ./start.sh TASKS_DIR --no-submit                           # only find, verify and pack the ZIP
#   ./start.sh TASKS_DIR --client client.py --rehunt 3-2,7-5   # server said INVALID_TEST: search these again
#
# TASKS_DIR: one folder per task with statement.md (or .pdf), N-correct.<ext>, N-1.<ext> ... N-5.<ext>
# (other layouts: put task.json into the task folder, see README). Requires Linux or WSL, python3 >= 3.10, g++.
# Output: $HB_RUN_DIR (default ./hackbot_run): final/hacks.zip, final/final_hacks.json, logs per task.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
die() { echo "ERROR: $*" >&2; exit 1; }

TASKS=""; CLIENT="${HB_CLIENT:-}"; SUBMIT=1; REHUNT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --client) CLIENT="$2"; shift 2 ;;
    --no-submit) SUBMIT=0; shift ;;
    --rehunt) REHUNT="$2"; shift 2 ;;   # e.g. 3-2,7-5: drop these hacks (server said INVALID_TEST) and search again
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) [ -z "$TASKS" ] && TASKS="$1" || die "unexpected argument $1"; shift ;;
  esac
done
[ -n "$TASKS" ] && [ -d "$TASKS" ] || die "usage: ./start.sh TASKS_DIR [--client client.py] [--no-submit]"
TASKS="$(cd "$TASKS" && pwd)"

# ---- 1. environment checks ----
[ "$(uname -s)" = "Linux" ] || die "run on Linux or inside WSL (CPU/memory limits use rlimit)"
command -v python3 >/dev/null || die "python3 not found"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "python3 >= 3.10 required"
command -v g++ >/dev/null || die "g++ not found (apt install g++)"
[ -n "${HB_KEY:-}" ] || die "set the model key: export HB_KEY=<team key>"
export HB_API_BASE="${HB_API_BASE:-https://hack-contest.hse-hack-club.ru}"
export HB_MODEL="${HB_MODEL:-Qwen/Qwen3-Coder-Next}"
export HB_LLM_PARALLEL="${HB_LLM_PARALLEL:-2}"
RUN="${HB_RUN_DIR:-$PWD/hackbot_run}"
mkdir -p "$RUN"
if [ "$SUBMIT" = 1 ]; then
  [ -n "$CLIENT" ] && [ -f "$CLIENT" ] || die "--client /path/to/client.py is needed to submit (or use --no-submit)"
  export HB_CLIENT="$(cd "$(dirname "$CLIENT")" && pwd)/$(basename "$CLIENT")"
fi
echo "== model: $HB_MODEL at $HB_API_BASE"
echo "== run dir: $RUN"

# ---- 2. tasks ----
python3 -I "$HERE/run.py" inspect --tasks "$TASKS" | tee "$RUN/inspect.txt"
IDS=$(sed -n 's/^task \([^:]*\): dir=.*/\1/p' "$RUN/inspect.txt")
[ -n "$IDS" ] || die "no tasks recognised in $TASKS"
N=$(echo "$IDS" | wc -w)

# ---- 3. exact limits (TL, TLE threshold, input size) from the judge, if the client is available ----
if [ -n "$CLIENT" ] && [ -f "$CLIENT" ]; then
  if python3 "$CLIENT" problems > "$RUN/problems.json" 2>/dev/null && python3 -c "import json,sys; json.load(open(sys.argv[1]))['problems']" "$RUN/problems.json" 2>/dev/null; then
    export HB_PROBLEMS_JSON="$RUN/problems.json"; echo "== judge limits: $RUN/problems.json"
  else
    echo "== judge limits unavailable, limits are parsed from the statements"
  fi
fi

# ---- 3b. --rehunt: forget the given hacks so that those solutions are searched again (cached tools are reused) ----
if [ -n "$REHUNT" ]; then
  python3 - "$RUN" "$REHUNT" <<'PYEOF'
import json, os, sys
run, keys = sys.argv[1], [k.strip() for k in sys.argv[2].split(",") if k.strip()]
for k in keys:
    t = k.rsplit("-", 1)[0]
    st = os.path.join(run, f"out_{t}", "state.json")
    if os.path.exists(st):
        d = json.load(open(st))
        d["hacks"].pop(k, None)
        d.get("candidates", {}).pop(k, None)
        json.dump(d, open(st, "w"), indent=1)
    for sub in ("hacks", "candidates"):
        f = os.path.join(run, f"out_{t}", sub, k + ".in")
        if os.path.exists(f):
            os.replace(f, f + ".rejected")
    print("== rehunt", k)
PYEOF
fi

# ---- 4. hunt: one process per task, CPU split between them ----
CORES=$(nproc)
W=$(( CORES / N )); [ "$W" -lt 2 ] && W=2
echo "== $N tasks, $W CPU workers each; logs: $RUN/log_<task>.txt"
T0=$(date +%s)
for id in $IDS; do
  ( python3 -I "$HERE/run.py" hunt --tasks "$TASKS" --only "$id" --work-dir "$RUN/work" --out-dir "$RUN/out_$id" \
        --workers "$W" >> "$RUN/log_$id.txt" 2>&1 || true
    python3 -I "$HERE/run.py" verify --tasks "$TASKS" --only "$id" --work-dir "$RUN/work" --out-dir "$RUN/out_$id" \
        >> "$RUN/log_$id.txt" 2>&1 || true
    echo "== task $id finished: $(grep -c '\[+\]' "$RUN/log_$id.txt" || true) hacks" ) &
done
wait
echo "== search took $(( $(date +%s) - T0 )) s"

# ---- 5. merge, keep only re-verified hacks (+ slowest inputs as TLE candidates), pack, submit ----
DRY=""; [ "$SUBMIT" = 1 ] || DRY="--dry"
python3 -I "$HERE/tools/final_submit.py" "$RUN/final" "$RUN"/out_* --tasks "$TASKS" $DRY | tee "$RUN/final_report.txt"
echo "== ZIP: $(ls "$RUN"/final/submissions/*.zip "$RUN"/final/hacks.zip 2>/dev/null | tail -1)"
