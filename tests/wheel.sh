#!/usr/bin/env bash
# Exercise the installed distribution away from the checkout, including its non-Python files.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
wheel=$(cd "$root" && uv run --offline --locked python -I -c '
from importlib.metadata import version
print("slurm_gpu_dispatch-" + version("slurm-gpu-dispatch") + "-py3-none-any.whl")
')
cd "${TMPDIR:-/tmp}"
run=(uv run --isolated --offline --python 3.12 --with "$root/dist/$wheel")
"${run[@]}" gpu-dispatch doctor
"${run[@]}" python -I -m slurm_gpu_dispatch plan "$root/examples/adaptive.json" \
    --sample "$root/examples/sample.json" | "${run[@]}" python -I -c '
import json, sys
from slurm_gpu_dispatch import registry
assert "site-packages" in registry.BOOTSTRAP.parent.parts, registry.BOOTSTRAP.parent
assert (registry.BOOTSTRAP.parent / "install-user.sh").is_file()
data = json.load(sys.stdin)
assert (data["decision"], data["gpus"]) == ("FIRST_FIT", 2), data
print("Installed wheel passed its offline plan check")
'
