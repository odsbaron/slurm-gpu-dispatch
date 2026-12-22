#!/usr/bin/env bash
# Replace this smoke test with your foreground launcher.
set -euo pipefail
printf 'run=%s slot=%s requested_gpus=%s\n' "$DISPATCH_RUN_ID" "$DISPATCH_SLOT" "$DISPATCH_GPUS"
printf 'checkpoints=%s\n' "$DISPATCH_CHECKPOINT_DIR"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
