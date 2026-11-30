#!/usr/bin/env bash
# Resolve GHIDRA_HOME for this repo's pinned Ghidra 12.2 install.
set -euo pipefail

if [[ -n ${GHIDRA_HOME:-} ]]; then
  :
elif command -v brew >/dev/null 2>&1 && brew --prefix ghidra >/dev/null 2>&1; then
  GHIDRA_HOME="$(brew --prefix ghidra)/libexec"
elif [[ $(uname -s) == Darwin ]]; then
  GHIDRA_HOME="/opt/homebrew/opt/ghidra/libexec"
else
  GHIDRA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}/ghidra/ghidra_12.2_PUBLIC"
fi

if [[ ! -d $GHIDRA_HOME ]]; then
  {
    echo "Ghidra 12.2 not found at: $GHIDRA_HOME"
    echo "Set GHIDRA_HOME, or install one: macOS brew install ghidra;"
    echo "Linux: unzip ghidra_12.2_PUBLIC_*.zip into ${XDG_DATA_HOME:-$HOME/.local/share}/ghidra/"
  } >&2
  exit 1
fi

cd "$GHIDRA_HOME" && pwd
