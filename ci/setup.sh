#!/usr/bin/env bash
# Installs what one CI job needs into ~/.local, on a machine that has bash, git, curl, tar and gzip.
# It is for CI machines: on your own, install uv, just, Node and pnpm the way you usually do.
#   ci/setup.sh python     uv, just and the pinned Godot
#   ci/setup.sh web        Node 26, the pnpm that web/package.json names, and just
#   ci/setup.sh e2e        uv, Node 26, the pnpm that web/package.json names, and just
# Node's official build also needs libatomic on the machine.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
bin="$HOME/.local/bin"
mkdir -p "$bin"
export PATH="$bin:$PATH"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# The digest is the one in the release's own SHA256SUMS file.
just_version=1.59.0
just_sha256=409044617b6f06517c1035e55ca38c8c856ff8b650e41bc2aa1ef82d5903a23e
just_file="just-$just_version-x86_64-unknown-linux-musl.tar.gz"
curl -fsSL -o "$tmp/$just_file" "https://github.com/casey/just/releases/download/$just_version/$just_file"
(cd "$tmp" && echo "$just_sha256  $just_file" | sha256sum -c --quiet)
tar -xzf "$tmp/$just_file" -C "$bin" just

install_uv() {
  curl -LsSf https://astral.sh/uv/install.sh | sh
}

install_node() {
  local base=https://nodejs.org/dist/latest-v26.x sums file
  sums="$(curl -fsSL "$base/SHASUMS256.txt")"
  file="$(awk '/-linux-x64\.tar\.gz$/ { print $2 }' <<<"$sums")"
  curl -fsSL -o "$tmp/$file" "$base/$file"
  (cd "$tmp" && grep " $file\$" <<<"$sums" | sha256sum -c --quiet)
  tar -xzf "$tmp/$file" -C "$HOME/.local" --strip-components=1
  npm install --global "$(node -p "require('$here/../web/package.json').packageManager")"
}

case "${1:-}" in
  python)
    install_uv
    "$here/install-godot.sh" "$bin"
    ;;
  web)
    install_node
    ;;
  e2e)
    install_uv
    install_node
    ;;
  *)
    echo "usage: ci/setup.sh python|web|e2e" >&2
    exit 2
    ;;
esac
