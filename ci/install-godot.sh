#!/usr/bin/env bash
# Installs the Godot build that harness/templates/sim.sh pins, checked against the same SHA-512.
# CI needs it on the PATH: the simulation tests skip without it, and a skipped test fails the run.
#   ci/install-godot.sh <bin-dir>
set -euo pipefail

bin="${1:?usage: ci/install-godot.sh <bin-dir>}"
here="$(cd "$(dirname "$0")" && pwd)"

# The pin has one home. This reads sim.sh's two assignments so the two cannot drift apart.
eval "$(grep -E '^GODOT(_SHA512)?=' "$here/../harness/templates/sim.sh")"
tag="${GODOT#Godot_v}"
tag="${tag%_linux*}"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/$GODOT.zip" "https://github.com/godotengine/godot/releases/download/$tag/$GODOT.zip"
echo "$GODOT_SHA512  $tmp/$GODOT.zip" | sha512sum -c --quiet
uv run --no-project python -m zipfile -e "$tmp/$GODOT.zip" "$tmp"
mkdir -p "$bin"
install -m 755 "$tmp/$GODOT" "$bin/godot"
"$bin/godot" --version
