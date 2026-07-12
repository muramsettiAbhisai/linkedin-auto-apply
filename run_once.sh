#!/bin/bash
# One guarded apply-run for cron: applies to 1 job, skips cleanly if a
# previous run is still going or the debug Chrome isn't up.
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
CONDA="${CONDA_BIN:-$(command -v conda)}"
ENV_NAME="${CONDA_ENV:-linkedinautomation}"
LOCK="$DIR/.run.lock"

cd "$DIR" || exit 1

# 1) skip if another run is still in progress (runs can exceed 5 min)
if ! mkdir "$LOCK" 2>/dev/null; then
    echo "[$(date '+%F %T')] previous run still active — skipping"
    exit 0
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT

# 1b) skip if ANY agent process is alive (orphaned child from a killed slot,
# or a manual run) — concurrent agents share one Chrome and over-apply
if pgrep -f "agent_runner.py" >/dev/null 2>&1; then
    echo "[$(date '+%F %T')] another agent_runner process is alive — skipping"
    exit 0
fi

# 2) skip if the debug Chrome (CDP :9222) isn't running
if ! nc -z -G1 localhost 9222 2>/dev/null; then
    echo "[$(date '+%F %T')] Chrome debug port 9222 not up — skipping"
    exit 0
fi

echo "[$(date '+%F %T')] starting 1-job apply run"
"$CONDA" run -n "$ENV_NAME" python agent_runner.py --count 1
echo "[$(date '+%F %T')] done (exit $?)"
