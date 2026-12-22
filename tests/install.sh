#!/usr/bin/env bash
# Linux-only installation test. All Slurm commands are non-functional stand-ins.
set -euo pipefail
sandbox=$(mktemp -d)
trap 'rm -rf -- "$sandbox"' EXIT
uv_exe=$(command -v uv)
export UV_PYTHON_INSTALL_DIR="$(uv python dir)"
export UV_CACHE_DIR="$(uv cache dir)"
export HOME="$sandbox/home"
mkdir -p "$HOME/.local/bin"
export PATH="$HOME/.local/bin:$PATH"
ln -s "$uv_exe" "$HOME/.local/bin/uv"
for client in squeue sbatch scontrol; do
    ln -s /bin/false "$HOME/.local/bin/$client"
done
cat > "$HOME/.local/bin/ssh" <<'FAKE'
#!/usr/bin/env bash
set -eu
[[ $6 == test-alias ]]
exec bash -c "$7"
FAKE
chmod +x "$HOME/.local/bin/ssh"
revision=$(git rev-parse HEAD)
base="$HOME/.local/share/slurm-gpu-dispatch"
uv run --offline --locked gpu-dispatch deploy test-alias
gpu-dispatch doctor --slurm
[[ $(readlink "$base/current") == "$base/releases/$revision" ]]
uv run --offline --locked gpu-dispatch deploy test-alias
other=0000000000000000000000000000000000000000
git archive HEAD | bash src/slurm_gpu_dispatch/runtime/install-user.sh "$other"
[[ $(readlink "$base/current") == "$base/releases/$other" ]]
bash src/slurm_gpu_dispatch/runtime/install-user.sh --rollback
[[ $(readlink "$base/current") == "$base/releases/$revision" ]]
gpu-dispatch plan "$base/current/examples/fixed.json"
