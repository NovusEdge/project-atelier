#!/usr/bin/env bash
# Prepares a Boat VM for runs: when BOAT_BASE_SNAPSHOT is empty, and once to make that snapshot.
# Run as root from a directory that holds ph and run.sh, with PH_GPU_KEY_B64 set to the GPU
# box key, base64-encoded. Runs happen as user ph because Claude Code refuses
# --dangerously-skip-permissions as root.
set -euo pipefail
src="$(cd "$(dirname "$0")" && pwd)"

id ph >/dev/null 2>&1 || useradd --create-home --shell /bin/bash ph
mkdir -p /work /opt/ph /home/ph/.ssh
install -m 755 "$src/ph" "$src/run.sh" "$src/guard" /opt/ph/
install -m 644 "$src/settings.json" /opt/ph/
ln -sf /opt/ph/ph /usr/local/bin/ph
printf '%s' "$PH_GPU_KEY_B64" | base64 -d > /home/ph/.ssh/gpu
chmod 700 /home/ph/.ssh
chmod 600 /home/ph/.ssh/gpu
chown -R ph:ph /work /home/ph

# Boat's image installs claude for its default user; a native install under that user's home is
# not reachable by ph, so copy the binary onto the shared PATH.
if ! sudo -u ph -H bash -lc 'command -v claude' >/dev/null; then
  found="$(command -v claude || sudo -u user -H bash -lc 'command -v claude' || true)"
  [ -n "$found" ] || { echo "bootstrap: claude is not installed" >&2; exit 1; }
  install -m 755 "$(readlink -f "$found")" /usr/local/bin/claude
fi
# The cart-pole template's video needs Xvfb, Mesa and ffmpeg. Only runs that render need them,
# so sim.sh installs them on first use through this fixed script, the one command ph may run as
# root, with no arguments. sim.sh fetches Godot itself, into ph's cache.
printf '%s\n' '#!/usr/bin/env bash' 'set -euo pipefail' 'exec 9>/var/lock/ph-sim-tools' 'flock 9' \
  'command -v xvfb-run >/dev/null && command -v ffmpeg >/dev/null && exit 0' \
  'pkgs=(xvfb xauth libgl1 libgl1-mesa-dri libglx-mesa0 libfontconfig1 libxcursor1 libxinerama1 libxrandr2 libxi6 ffmpeg)' \
  'export DEBIAN_FRONTEND=noninteractive' \
  'apt-get install -y -qq --no-install-recommends "${pkgs[@]}" >/dev/null 2>&1 \' \
  '  || { apt-get update -qq && apt-get install -y -qq --no-install-recommends "${pkgs[@]}" >/dev/null; }' \
  > /opt/ph/install-sim-tools
chmod 755 /opt/ph/install-sim-tools
echo 'ph ALL=(root) NOPASSWD: /opt/ph/install-sim-tools ""' > /etc/sudoers.d/ph-sim-tools
chmod 440 /etc/sudoers.d/ph-sim-tools

for tool in claude python3 ssh tar; do
  sudo -u ph -H bash -lc "command -v $tool" >/dev/null || { echo "bootstrap: $tool is not on ph's PATH" >&2; exit 1; }
done
sudo -u ph -H bash -lc 'claude --version'
