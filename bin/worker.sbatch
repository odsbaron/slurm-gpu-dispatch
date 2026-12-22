#!/usr/bin/env bash
# Slurm runs the batch script on the allocated node. Keep the task in the foreground.
set -euo pipefail
umask 077
: "${SLURM_JOB_ID:?run via sbatch}"
[[ $# -ge 3 ]] || exit 2
run_dir=$1
export DISPATCH_RUN_ID=$2 DISPATCH_GPUS=$3 DISPATCH_SLOT=${SLURM_ARRAY_TASK_ID:-0}
shift 3
[[ $run_dir == /* && $DISPATCH_SLOT =~ ^[0-9]+$ && $DISPATCH_GPUS =~ ^[1-9][0-9]*$ ]] || exit 2
slot="$run_dir/slots/$DISPATCH_SLOT"
export DISPATCH_CHECKPOINT_DIR="$slot/checkpoints"
mkdir -p "$DISPATCH_CHECKPOINT_DIR"
record() {
    printf '%s job=%s restart=%s time=%s\n' "$1" "$SLURM_JOB_ID" "${SLURM_RESTART_COUNT:-0}" \
        "$(date -u +%FT%TZ)" > "$slot/status.$$"
    mv -f "$slot/status.$$" "$slot/status"
}
record STARTED
rc=0
/bin/bash "$run_dir/task.sh" "$@" || rc=$?
record "EXIT=$rc"
exit "$rc"
