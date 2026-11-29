#!/usr/bin/env bash
# hackbot: one command for the jury.
#
#   export HB_KEY=<team key>          # model API key (TEAM_API_KEY or HACK_TOKEN are used too if HB_KEY is not set)
#   ./start.sh TASKS --client /path/to/client.py     # find counter-tests and submit them through client.py
#   ./start.sh TASKS --no-submit                     # only find, verify and pack the ZIP
#
# TASKS: a folder of task folders, ONE task folder, a .zip / .tar.gz archive of them, or several of these.
# A task folder: statement.md (or .pdf/.txt/.html), N-correct.<ext>, N-1.<ext> ... N-5.<ext> (or task.json).
# Time: the whole run finishes within HB_TIME_BUDGET seconds (default 1800 = 30 min for all tasks together).
# Found tests are submitted early (after the cheap phase) and then every HB_SUBMIT_EVERY seconds, so a run that
# is cut off still has its tests on the server. Up to HB_PASSES (default 3) passes while time remains: later
# passes search only unbroken solutions or tests the server rejected, with new seeds and a larger model budget.
# Requires Linux or WSL, python3 >= 3.10, g++. Output: $HB_RUN_DIR (default ./hackbot_run).
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
T_START=$(date +%s)
die() { echo "ERROR: $*" >&2; exit 1; }
BUDGET="${HB_TIME_BUDGET:-1800}"
[[ "$BUDGET" =~ ^[0-9]+$ && ${#BUDGET} -le 8 ]] || die "HB_TIME_BUDGET must be a positive integer"
BUDGET=$((10#$BUDGET))
(( BUDGET > 0 )) || die "HB_TIME_BUDGET must be positive"
(( BUDGET <= 1800 )) || BUDGET=1800
if [[ "${1:-}" == --_supervised ]]; then
  T_START="$2"; DEADLINE="$3"; shift 3
  BUDGET=$((DEADLINE - T_START))
else
  DEADLINE=$((T_START + BUDGET))
  if [[ -n "${HB_DEADLINE:-}" ]]; then
    DEADLINE=$(python3 -c 'import math, sys; deadline=float(sys.argv[2]); print(min(int(sys.argv[1]),math.floor(deadline)) if deadline > 0 else int(sys.argv[1]))' "$DEADLINE" "$HB_DEADLINE") || die "invalid HB_DEADLINE"
  fi
  exec python3 "$HERE/scripts/run_until.py" --total "$DEADLINE" bash "$HERE/start.sh" --_supervised "$T_START" "$DEADLINE" "$@"
fi
export HB_DEADLINE=$DEADLINE
until_time() { local cutoff="$1"; shift; python3 "$HERE/scripts/run_until.py" "$cutoff" "$@"; }
left() { echo $(( DEADLINE - $(date +%s) )); }

INPUTS=(); CLIENT="${HB_CLIENT:-}"; SUBMIT=1; REHUNT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --client|--rehunt)
      if [[ $# -lt 2 || -z "${2:-}" || "$2" == -* ]]; then die "$1 requires a value"; fi
      if [[ "$1" == --client ]]; then CLIENT="$2"; else REHUNT="$2"; fi
      shift 2 ;;
    --no-submit) SUBMIT=0; shift ;;
    --) shift; INPUTS+=("$@"); break ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    -*) die "unknown option: $1" ;;
    *) INPUTS+=("$1"); shift ;;
  esac
done
[ ${#INPUTS[@]} -gt 0 ] || die "usage: ./start.sh TASKS [--client client.py] [--no-submit]"

[[ -z "$CLIENT" || -f "$CLIENT" ]] || die "client file not found: $CLIENT"
for x in "${INPUTS[@]}"; do [[ -f "$x" || -d "$x" ]] || die "input not found: $x"; done

# ---- 1. environment, time budget ----
[ "$(uname -s)" = "Linux" ] || die "run on Linux or inside WSL (CPU/memory limits use rlimit)"
command -v python3 >/dev/null || die "python3 not found"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "python3 >= 3.10 required"
command -v g++ >/dev/null || die "g++ not found (apt install g++)"
MARGIN="${HB_FINAL_MARGIN:-150}"
[[ "$MARGIN" =~ ^[0-9]+$ && ${#MARGIN} -le 8 ]] || die "HB_FINAL_MARGIN must be a nonnegative integer"
MARGIN=$((10#$MARGIN))
# Short local runs divide the same overall budget between search, replay, and packaging.
MAX_MARGIN=$(( (BUDGET + 2) / 3 ))
(( MARGIN < 2 && BUDGET >= 3 )) && MARGIN=2
(( MARGIN > MAX_MARGIN )) && MARGIN=$MAX_MARGIN
HUNT_END=$(( DEADLINE - MARGIN ))
PACK_RESERVE=$(( (MARGIN + 1) / 2 ))
VERIFY_END=$(( DEADLINE - PACK_RESERVE ))
RUN="${HB_RUN_DIR:-$PWD/hackbot_run}"
mkdir -p -- "$RUN" || die "cannot create run directory: $RUN"
RUN="$(cd -- "$RUN" && pwd -P)" || die "cannot enter run directory"

# client.py: given, or found next to the tasks / in the current folder / in the repo
if [ -z "$CLIENT" ]; then
  roots=("$PWD" "$(dirname -- "${INPUTS[0]}")" "${INPUTS[0]%/}/.." "$HERE")
  for root in "${roots[@]}"; do
    if [[ -f "$root/client.py" ]]; then CLIENT="$root/client.py"; break; fi
  done
  if [[ -z "$CLIENT" && "$SUBMIT" = 1 ]]; then
    for root in "${roots[@]}" "$HERE/.."; do
      if [[ -f "$root/client/client.py" ]]; then CLIENT="$root/client/client.py"; break; fi
    done
  fi
fi
if [[ -n "$CLIENT" ]]; then
  client_dir="$(cd -- "$(dirname -- "$CLIENT")" && pwd -P)" || die "cannot resolve client path"
  CLIENT="$client_dir/$(basename -- "$CLIENT")"
fi
if [ "$SUBMIT" = 1 ] && { [ -z "$CLIENT" ] || [ ! -f "$CLIENT" ]; }; then
  echo "WARNING: client.py not found: tests will only be packed (pass --client /path/to/client.py)"; SUBMIT=0
fi
[ -n "$CLIENT" ] && export HB_CLIENT="$CLIENT"

# model key: HB_KEY, else TEAM_API_KEY / HACK_TOKEN, else the client's token file
HB_KEY="${HB_KEY:-${TEAM_API_KEY:-${HACK_TOKEN:-}}}"
if [ -z "$HB_KEY" ] && [ -n "$CLIENT" ] && [ -f "$(dirname "$CLIENT")/.secrets/participant.token" ]; then
  HB_KEY="$(cat "$(dirname "$CLIENT")/.secrets/participant.token")"
fi
[ -n "$HB_KEY" ] || die "set the model key: export HB_KEY=<team key> (TEAM_API_KEY / HACK_TOKEN work too)"
export HB_KEY
# the team key also authorises client.py, unless it has its own token
if [ -n "$CLIENT" ] && [ -z "${HACK_TOKEN:-}" ] && [ ! -f "$(dirname "$CLIENT")/.secrets/participant.token" ]; then
  export HACK_TOKEN="$HB_KEY"
fi
export HB_API_BASE="${HB_API_BASE:-https://hack-contest.hse-hack-club.ru}"
export HB_MODEL="${HB_MODEL:-Qwen/Qwen3-Coder-Next}"
export HB_LLM_PARALLEL="${HB_LLM_PARALLEL:-12}"
export HB_GEN_ENSEMBLE="${HB_GEN_ENSEMBLE:-3}"   # the organisers raised the parallel-request limit
export HB_ROLES="${HB_ROLES:-math_review}"
if [[ "${HB_ROLES//[[:space:]]/}" =~ ^(math_review|rng)(,(math_review|rng))*$ ]]; then
  export HB_HOURLY_TOKENS="${HB_HOURLY_TOKENS:-0}"
  export HB_RAW_SECONDS="${HB_RAW_SECONDS:-0}"
  export HB_TOKEN_BUDGET="${HB_TOKEN_BUDGET:-0}" HB_SOL_TOKENS="${HB_SOL_TOKENS:-0}"
fi
export HB_LLM_TIMEOUT="${HB_LLM_TIMEOUT:-300}"
echo "== model: $HB_MODEL at $HB_API_BASE"
echo "== run dir: $RUN; time budget ${BUDGET}s (until $(date -d @$DEADLINE +%T))"

# ---- 2. tasks: folders and/or archives -> one folder of task folders ----
TASKS="$RUN/tasks_input"
# A prior staged task or archive may itself be today's input. Keep that source intact.
if [[ -e "$TASKS" ]]; then
  previous="$(realpath -- "$TASKS")" || die "cannot resolve staged inputs"
  for x in "${INPUTS[@]}"; do
    source="$(realpath -- "$x")" || die "cannot resolve input: $x"
    if [[ "$source" == "$previous" || "$source" == "$previous/"* ]]; then
      TASKS="$(mktemp -d -- "$RUN/tasks_input.XXXXXXXX")" || die "cannot stage inputs"
      break
    fi
  done
fi
if [[ "$TASKS" == "$RUN/tasks_input" ]]; then rm -rf -- "$TASKS" || die "cannot reset staged inputs"; fi
mkdir -p -- "$TASKS" || die "cannot stage inputs"
k=0
for x in "${INPUTS[@]}"; do
  k=$((k + 1))
  if [ -f "$x" ]; then
    mkdir -p "$TASKS/in$k"
    python3 - "$x" "$TASKS/in$k" <<'PYEOF' || die "cannot unpack $x"
import sys, tarfile, zipfile
src, dst = sys.argv[1:3]
if zipfile.is_zipfile(src):
    zipfile.ZipFile(src).extractall(dst)
else:
    tarfile.open(src).extractall(dst)
PYEOF
    SRC="$TASKS/in$k"
  elif [ -d "$x" ]; then
    SRC="$(cd "$x" && pwd)"
  else
    die "not found: $x"
  fi
  # copy every task found under SRC (a folder of tasks, a single task, or one wrapping folder)
  python3 - "$HERE" "$SRC" "$TASKS" "$RUN" <<'PYEOF' || die "cannot copy task input: $x"
import os, shutil, sys
here, src, dst, run = sys.argv[1:]
sys.path.insert(0, here)
from hb.tasks import discover

def skip_output(directory, names):
    return [name for name in names if os.path.realpath(os.path.join(directory, name)) in (run, dst)]

for t in discover(src):
    target = os.path.join(dst, t.id)
    if os.path.abspath(t.dir) != os.path.abspath(target) and not os.path.exists(target):
        shutil.copytree(t.dir, target, ignore=skip_output)
PYEOF
  [ -d "$TASKS/in$k" ] && rm -rf "$TASKS/in$k"
done
cd "$RUN"
python3 -I "$HERE/run.py" inspect --tasks "$TASKS" --work-dir "$RUN/work" --out-dir "$RUN/out_inspect" | tee "$RUN/inspect.txt"
mapfile -t IDS < <(sed -n 's/^task \([^:]*\): dir=.*/\1/p' "$RUN/inspect.txt")
(( ${#IDS[@]} > 0 )) || die "no tasks recognised in ${INPUTS[*]}"

# ---- 3. exact limits (TL, TLE threshold, input size) from the judge ----
if [ -n "$CLIENT" ]; then
  LOOKUP_END=$(( $(date +%s) + 60 ))
  EARLY_LIMIT=$(( T_START + (BUDGET + 9) / 10 ))
  (( LOOKUP_END > EARLY_LIMIT )) && LOOKUP_END=$EARLY_LIMIT
  (( LOOKUP_END > HUNT_END )) && LOOKUP_END=$HUNT_END
  if until_time "$LOOKUP_END" python3 "$CLIENT" problems > "$RUN/problems.json" 2>/dev/null && python3 -c "import json,sys; json.load(open(sys.argv[1]))['problems']" "$RUN/problems.json" 2>/dev/null; then
    export HB_PROBLEMS_JSON="$RUN/problems.json"; echo "== judge limits: $RUN/problems.json"
  else
    echo "== judge limits unavailable, limits are parsed from the statements"
  fi
fi

# ---- helpers: rehunt, what to search again, submission of a snapshot ----
rehunt() {
  python3 - "$RUN" "$1" "$TASKS" "$HERE" "${2:-}" <<'PYEOF'
import json, os, sys
run, raw_keys, tasks, here, mode = sys.argv[1:]
keys = [key.strip() for key in raw_keys.split(",")]
if mode == "explicit":
    sys.path.insert(0, here)
    from hb.tasks import discover
    known = {f"{task.id}-{sol}" for task in discover(tasks) for sol in task.wrong}
    unknown = [key for key in keys if key not in known]
    if unknown:
        sys.exit("Unknown --rehunt solution(s): " + ", ".join(repr(k) for k in unknown))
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
}
if [[ -n "$REHUNT" ]]; then rehunt "$REHUNT" explicit || die "cannot apply --rehunt"; fi

to_rehunt() {   # not reproduced by verify, or rejected by the server (INVALID_TEST / NOT_HACKED)
  python3 - "$RUN" <<'PYEOF'
import glob, json, os, sys
run = sys.argv[1]
bad = set()
for st in glob.glob(os.path.join(run, "out_*", "state.json")):
    try:
        for k, v in json.load(open(st))["hacks"].items():
            if v.get("verified") is False:
                bad.add(k)
    except (OSError, ValueError, KeyError, TypeError) as err:
        print(f"Cannot read {st}: {err}", file=sys.stderr)
srv = os.path.join(run, "final", "final_server_results.json")
if os.path.exists(srv):
    for k, v in json.load(open(srv)).items():
        if str(v).upper() in ("INVALID_TEST", "NOT_HACKED"):
            bad.add(k)
print(",".join(sorted(bad)))
PYEOF
}

unbroken_tasks() {
  python3 - "$RUN" "$TASKS" "$HERE" <<'PYEOF'
import json, os, sys
run, tasks, here = sys.argv[1:4]
sys.path.insert(0, here)
from hb.tasks import discover
left = []
for t in discover(tasks):
    st = os.path.join(run, f"out_{t.id}", "state.json")
    try:
        hacked = set(json.load(open(st))["hacks"]) if os.path.exists(st) else set()
    except (OSError, ValueError, KeyError, TypeError) as err:
        print(f"Cannot read {st}: {err}", file=sys.stderr)
        hacked = set()
    if any(f"{t.id}-{s}" not in hacked for s in t.wrong):
        left.append(t.id)
for task_id in left:
    print(task_id)
PYEOF
}

DRY=""; [ "$SUBMIT" = 1 ] || DRY="--dry"
submit_snapshot() {   # label, poll seconds, maximum duration, optional lock wait, optional absolute cutoff
  (
    end=$(( $(date +%s) + $3 ))
    (( end > ${5:-DEADLINE} )) && end=$(( ${5:-DEADLINE} ))
    remaining=$(( end - $(date +%s) ))
    (( remaining > 0 )) || exit 124
    if [ "${4:-}" = wait ]; then flock -w "$remaining" 9 || exit 124; else flock -n 9 || exit 0; fi
    S="$RUN/snap"; rm -rf "$S"; mkdir -p "$S"
    dirs=()
    for d in "$RUN"/out_*; do
      [ -d "$d" ] && [[ "$d" != "$RUN/out_inspect" ]] && dirs+=("$d")
    done
    (( ${#dirs[@]} > 0 )) || exit 3
    until_time "$end" cp -r "${dirs[@]}" "$S/" || exit $?
    [ -n "$(find "$S" \( -path "*/hacks/*.in" -o -path "*/candidates/*.in" \) -print -quit)" ] || exit 3
    report="$RUN/submit_$1.txt"
    HB_SUBMIT_WAIT="$2" HB_SUBMIT_RETRIES=2 until_time "$end" \
      python3 -I "$HERE/tools/final_submit.py" "$RUN/final" "$S"/out_* --tasks "$TASKS" $DRY > "$report" 2>&1
    status=$?
    if (( status != 0 )); then
      echo "== snapshot $1 incomplete (exit $status); see $report" >&2
      exit "$status"
    fi
    cp "$report" "$RUN/.final_report.tmp" && mv -f "$RUN/.final_report.tmp" "$RUN/final_report.txt" || exit 1
    verb="packed"
    if grep -q '^server_submit ' "$report"; then verb="submitted"; fi
    echo "== $verb ($1): $(grep -m1 'tests (' "$report")"
  ) 9>"$RUN/.submit.lock"
}

# periodic submission: whatever is found so far is on the server even if the run is cut off
(
  timer_pid=""
  trap 'if [ -n "$timer_pid" ]; then kill "$timer_pid" 2>/dev/null; wait "$timer_pid" 2>/dev/null; fi; exit 0' TERM INT
  interval="${HB_FIRST_SUBMIT:-300}"
  while [ "$(left)" -gt $(( MARGIN + 30 )) ]; do
    sleep "$interval" &
    timer_pid=$!
    wait "$timer_pid" || exit 0
    timer_pid=""
    [ "$(left)" -gt $(( MARGIN + 30 )) ] || break
    submit_snapshot "t$(( $(date +%s) - T_START ))" 15 120 nowait "$HUNT_END"
    interval="${HB_SUBMIT_EVERY:-240}"
  done
) &
SUBMITTER=$!

# ---- 4. passes ----
PASSES="${HB_PASSES:-3}"
BASE_SEED="${HB_SEED:-0}"
BASE_SOL="${HB_SOL_TOKENS:-80000}"
CORES=$(nproc)
started_pass=0
for PASS in $(seq 1 "$PASSES"); do
  if [ "$PASS" -gt 1 ]; then
    [ "$(left)" -gt $(( MARGIN + 240 )) ] || { echo "== no time for pass $PASS"; break; }
    BAD="$(to_rehunt)"
    [ -n "$BAD" ] && rehunt "$BAD"
    mapfile -t IDS_PASS < <(unbroken_tasks)
    (( ${#IDS_PASS[@]} > 0 )) || { echo "== every solution has a test: no more passes"; break; }
    SOL=$BASE_SOL
    if (( BASE_SOL > 0 && BASE_SOL < 240000 )); then
      SOL=$(( BASE_SOL * PASS )); [ "$SOL" -gt 240000 ] && SOL=240000
    fi
    export HB_SEED=$(( BASE_SEED + PASS - 1 )) HB_SOL_TOKENS=$SOL
    echo "== pass $PASS: tasks with unbroken solutions: ${IDS_PASS[*]} (HB_SEED=$HB_SEED, HB_SOL_TOKENS=$HB_SOL_TOKENS)"
  else
    IDS_PASS=("${IDS[@]}")
  fi
  NP=${#IDS_PASS[@]}
  W=$(( CORES / NP )); [ "$W" -lt 2 ] && W=2
  HUNT_LIMIT=$(( HUNT_END - $(date +%s) ))
  (( HUNT_LIMIT > 0 )) || { echo "== search deadline reached before pass $PASS"; break; }
  echo "== pass $PASS: $NP tasks, $W CPU workers each, at most ${HUNT_LIMIT}s; logs: $RUN/log_<task>.txt"
  T0=$(date +%s); PIDS=(); started_pass=1
  for id in "${IDS_PASS[@]}"; do
    ( echo "===== pass $PASS =====" >> "$RUN/log_$id.txt"
      until_time "$HUNT_END" python3 -I "$HERE/run.py" hunt --tasks "$TASKS" --only "$id" --work-dir "$RUN/work" \
          --out-dir "$RUN/out_$id" --workers "$W" >> "$RUN/log_$id.txt" 2>&1
      hunt_status=$?
      verify_status=skipped
      if (( $(date +%s) < VERIFY_END )); then
        until_time "$VERIFY_END" python3 -I "$HERE/run.py" verify --tasks "$TASKS" --only "$id" \
          --work-dir "$RUN/work" --out-dir "$RUN/out_$id" >> "$RUN/log_$id.txt" 2>&1
        verify_status=$?
      fi
      echo "== task $id pass $PASS finished (hunt=$hunt_status, verify=$verify_status); see out_$id/state.json for unique results" ) &
    PIDS+=($!)
  done
  wait "${PIDS[@]}"
  echo "== pass $PASS took $(( $(date +%s) - T0 ))s, $(left)s left"
  if [ "$(left)" -gt $(( MARGIN + 60 )) ]; then
    submit_snapshot "pass$PASS" 30 150 wait "$HUNT_END"
  fi
done

# ---- 5. final submission (always) ----
kill "$SUBMITTER" 2>/dev/null; wait "$SUBMITTER" 2>/dev/null
HARD=$(left)
(( HARD > 0 )) || { echo "== deadline reached before final snapshot" >&2; exit 124; }
W_FINAL=$(( HARD / 2 )); (( W_FINAL > 60 )) && W_FINAL=60
submit_snapshot "final" "$W_FINAL" "$HARD" wait
final_status=$?
if (( final_status == 3 )); then
  echo "== final snapshot: no inputs to pack"
  (( started_pass )) || exit 124
  echo "== total $(( $(date +%s) - T_START ))s (budget ${BUDGET}s)"
  exit 0
elif (( final_status != 0 )); then
  echo "== final snapshot incomplete (exit $final_status); previous completed reports remain in $RUN" >&2
else
  [ ! -f "$RUN/submit_final.txt" ] || tail -40 "$RUN/submit_final.txt"
fi
echo "== total $(( $(date +%s) - T_START ))s (budget ${BUDGET}s)"
if (( final_status == 0 )) && [ -f "$RUN/final/hacks.zip" ]; then echo "== ZIP: $RUN/final/hacks.zip"; fi
(( started_pass )) || exit 124
exit "$final_status"
