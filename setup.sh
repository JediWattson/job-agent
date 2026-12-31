#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")"
mkdir -p .local
if [ ! -e .local/config.toml ]; then cp config.example.toml .local/config.toml; fi
python3.12 -m venv .local/venv
.local/venv/bin/python -m pip install -r requirements.txt
python3.14 -m venv .local/hermes-venv
if [ ! -d .local/hermes-src ]; then
    git clone --depth=1 --branch v1.1.2 --single-branch https://github.com/NousResearch/hermes-agent.git .local/hermes-src
fi
if [ "$(git -C .local/hermes-src rev-parse HEAD)" != d8778557d325ba4ad5c7da02ec9717c7e7b72e66 ]; then
    echo "Hermes checkout differs from the pinned version. Check .local/hermes-src." >&2
    exit 1
fi
.local/hermes-venv/bin/python -m pip install -e .local/hermes-src
HF_HOME="$PWD/.local/hf" HF_HUB_DISABLE_XET=1 .local/venv/bin/hf download \
    mlx-community/Qwen3.5-9B-MLX-4bit --revision 938d8919941c6e7efd3c7150eff7fe9d12afa631 \
    --local-dir .local/qwen35-9b
