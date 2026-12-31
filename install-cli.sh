#!/bin/sh
set -eu
cd "$(dirname "$0")"
dest="$HOME/.local/bin/job-agent"
mkdir -p "$HOME/.local/bin"
if [ -L "$dest" ] && [ "$(readlink "$dest")" = "$PWD/jobs" ]; then
    echo "Already installed at $dest"
elif [ -e "$dest" ] || [ -L "$dest" ]; then
    echo "Refusing to overwrite $dest" >&2
    exit 1
else
    ln -s "$PWD/jobs" "$dest"
    echo "Installed at $dest"
fi
