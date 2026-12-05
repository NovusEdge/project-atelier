#!/usr/bin/env bash
# Installs the research toolchain into a Boat VM (Ubuntu 24.04, no GPU), for every user including ph.
# Run as root. Safe to re-run: each step skips what is already there. Then run smoke.py as ph.
#
#   research-tools.sh            everything
#   PH_SKIP_TORCH=1 ...          skip CPU torch (about 900 MB)
#   PH_SKIP_PI=1 ...             skip the pi agent harness
#
# The Boat base image already has python3 3.12, node 24, npm, uv, git, gcc, ffmpeg, docker and claude.
# What this adds:
#   /opt/ph/venv     Python 3.12 venv on everyone's PATH: MuJoCo, dm_control, Gymnasium, the scientific
#                    stack and CPU torch. MuJoCo renders offscreen with OSMesa (there is no GPU in the VM).
#   /opt/godot       Godot (headless-capable editor binary) as `godot`, for game-engine simulations.
#   pi               the pi coding agent (npm), the platform-model harness behind run.sh.
#   /etc/profile.d/ph-research.sh   PATH and rendering variables for login shells.
set -euo pipefail

GODOT_VERSION=${GODOT_VERSION:-4.7.2-stable}
PI_VERSION=${PI_VERSION:-1.7.0}
VENV=/opt/ph/venv
export DEBIAN_FRONTEND=noninteractive

log() { printf '\n== %s\n' "$*"; }

log "system packages"
apt-get update -qq
# libosmesa6: MuJoCo's software renderer. xvfb + mesa: a virtual display for Godot or any GL tool.
apt-get install -y -qq --no-install-recommends \
  libosmesa6 libgl1 libglu1-mesa libegl1 libgles2 libglfw3 mesa-utils xvfb xauth \
  unzip jq ca-certificates libfontconfig1 libxi6 libxrandr2 libxinerama1 libxcursor1 >/dev/null

log "python venv at $VENV"
mkdir -p /opt/ph
[ -x "$VENV/bin/python" ] || uv venv -q --python /usr/bin/python3 "$VENV"
pip() { uv pip install -q --python "$VENV/bin/python" "$@"; }
pip numpy scipy pandas matplotlib scikit-learn h5py tqdm pyyaml rich \
    "imageio[ffmpeg]" pillow jupyterlab ipykernel \
    mujoco "gymnasium[mujoco]" dm_control
if [ "${PH_SKIP_TORCH:-0}" != 1 ]; then
  pip --index-url https://download.pytorch.org/whl/cpu torch
fi
chmod -R a+rX "$VENV"

log "godot $GODOT_VERSION"
if ! /opt/godot/godot --version 2>/dev/null | grep -q "${GODOT_VERSION%-stable}"; then
  tmp=$(mktemp -d)
  curl -fsSL -o "$tmp/godot.zip" \
    "https://github.com/godotengine/godot/releases/download/${GODOT_VERSION}/Godot_v${GODOT_VERSION}_linux.x86_64.zip"
  unzip -q "$tmp/godot.zip" -d "$tmp"
  install -d /opt/godot
  install -m 755 "$tmp/Godot_v${GODOT_VERSION}_linux.x86_64" /opt/godot/godot
  rm -rf "$tmp"
fi
ln -sf /opt/godot/godot /usr/local/bin/godot

if [ "${PH_SKIP_PI:-0}" != 1 ]; then
  log "pi $PI_VERSION"
  npm ls -g "@earendil-works/pi-coding-agent@$PI_VERSION" >/dev/null 2>&1 ||
    npm install -g --silent "@earendil-works/pi-coding-agent@$PI_VERSION"
fi

log "environment"
cat > /etc/profile.d/ph-research.sh <<EOF
# Written by infra/sandbox/research-tools.sh.
export PATH=$VENV/bin:\$PATH
export MUJOCO_GL=osmesa            # no GPU in the VM: software offscreen rendering
export PYOPENGL_PLATFORM=osmesa
export GODOT_SILENCE_ROOT_WARNING=1
EOF
chmod 644 /etc/profile.d/ph-research.sh
# Non-login shells (Boat's command API, run.sh) read /etc/environment, not profile.d.
grep -q '^MUJOCO_GL=' /etc/environment || printf 'MUJOCO_GL=osmesa\nPYOPENGL_PLATFORM=osmesa\n' >> /etc/environment

log "versions"
"$VENV/bin/python" -c "import mujoco, gymnasium, dm_control, numpy; print('mujoco', mujoco.__version__, '| gymnasium', gymnasium.__version__, '| numpy', numpy.__version__)"
[ "${PH_SKIP_TORCH:-0}" = 1 ] || "$VENV/bin/python" -c "import torch; print('torch', torch.__version__)"
godot --version
[ "${PH_SKIP_PI:-0}" = 1 ] || pi --version 2>/dev/null || echo "pi installed (no --version flag)"
echo "research-tools: done"
