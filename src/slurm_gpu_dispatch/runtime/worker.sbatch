#!/bin/sh
# Slurm spools this bootstrap. Both paths refer to shared storage on the compute node.
set -eu
: "${SLURM_JOB_ID:?run via sbatch}"
interpreter=$1
shift
exec "$interpreter" -I -B "$1/worker.py" "$@"
