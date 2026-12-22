#!/usr/bin/env bash
# On Linux, read a committed archive from stdin or switch back to the last good release.
set -euo pipefail
umask 077
base="$HOME/.local/share/slurm-gpu-dispatch"
entry="$HOME/.local/bin/gpu-dispatch"
target="$base/current/bin/dispatch-uv"
uv="$HOME/.local/bin/uv"
[[ -x $uv ]] || uv=$(command -v uv)
unset UV_PROJECT_ENVIRONMENT VIRTUAL_ENV
mkdir -p "$base/releases" "$HOME/.local/bin" "$HOME/.config/slurm-gpu-dispatch"
exec 9>"$base/install.lock"
flock -n 9 || { echo 'Another installation is in progress' >&2; exit 1; }
if [[ -e "$entry" || -L "$entry" ]]; then
    [[ $(readlink "$entry" || true) == "$target" ]] || { echo 'Refusing to overwrite an existing command' >&2; exit 1; }
fi
for link in current previous; do
    [[ ! -e "$base/$link" || -L "$base/$link" ]] || { echo 'Expected a release link' >&2; exit 1; }
done
old=$(readlink "$base/current" || true)
if [[ ${1:-} == --rollback ]]; then
    release=$(readlink "$base/previous" || true)
    [[ $release == "$base/releases/"* && -e "$release/.ready" ]] || { echo 'No previous release' >&2; exit 1; }
else
    [[ ${1:-} =~ ^[a-f0-9]{40}$ ]] || { echo 'Expected a full Git commit ID' >&2; exit 1; }
    release="$base/releases/$1"
    if [[ -f "$release/.ready" ]]; then
        cat >/dev/null
    else
        if [[ -e "$release" ]]; then
            mv -T "$release" "$release.incomplete.$(date +%s).$$"
        fi
        mkdir "$release"
        tar -xf - -C "$release" --no-same-owner
        (cd "$release" && "$uv" sync --python 3.12 --managed-python --offline --locked --no-python-downloads --no-editable)
        # Preserve the existing login symlink and rollback path across layout changes.
        mkdir "$release/bin"
        ln -s ../.venv/bin/gpu-dispatch "$release/bin/dispatch-uv"
        ln -s ../src/slurm_gpu_dispatch/runtime/install-user.sh "$release/bin/install-user"
    fi
fi
"$release/bin/dispatch-uv" doctor --slurm
"$release/bin/dispatch-uv" plan "$release/examples/fixed.json" >/dev/null
touch "$release/.ready"
switch_link() {
    ln -s "$1" "$base/$2.$$"
    mv -Tf "$base/$2.$$" "$base/$2"
}
if [[ -n "$old" && "$old" != "$release" ]]; then
    switch_link "$old" previous
fi
switch_link "$release" current
[[ -L "$entry" ]] || ln -s "$target" "$entry"
printf 'Active installation %s\n' "$release"
