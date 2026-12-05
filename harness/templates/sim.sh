#!/usr/bin/env bash
# Cart-pole simulation for one experiment, on this VM's CPU (no GPU job):
#   ph run <exp> -- bash sim.sh [--render] [CONFIG.json]
# Runs sim.gd on CONFIG (default sim.json) and writes its metrics to out/<CONFIG name>.json, so
# each configuration of an experiment keeps its own file. With --render it also writes the run as
# a video, out/<CONFIG name>.mp4. Godot renders only with a display, so the video comes from its
# OpenGL renderer under Xvfb, drawn by Mesa on the CPU.
set -euo pipefail
render=0
config=sim.json
for a in "$@"; do
  case $a in
    --render) render=1 ;;
    -* | *[!A-Za-z0-9._-]*) bad=1 ;;
    *.json) config=$a ;;
    *) bad=1 ;;
  esac
  if [ -n "${bad:-}" ]; then
    echo "sim.sh: bad argument '$a'; usage: sim.sh [--render] [CONFIG.json]" >&2
    exit 2
  fi
done
out="out/$(basename "$config" .json)"
mkdir -p out

# Godot is fetched on first use into ph's cache, checked against its published SHA-512, with only
# python3 and coreutils, so runs that never simulate never download it.
GODOT=Godot_v4.7-stable_linux.x86_64
GODOT_SHA512=b639ca9c1ddea39bb3df89bd5283a51ca6047467abe6b25e9436566f2b2082ede633025073989ecf39c7d5d3c2493d80ea13e3af6dd5e261bbf89e462d6d2214
godot="$(command -v godot || echo "$HOME/.cache/ph-sim/$GODOT")"
if [ ! -x "$godot" ]; then
  cache="$(dirname "$godot")"
  mkdir -p "$cache"
  if ! (
    set -e
    exec 9> "$cache/.lock"
    flock 9
    [ -x "$godot" ] && exit 0
    python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' \
      "https://github.com/godotengine/godot/releases/download/4.7-stable/$GODOT.zip" "$cache/$GODOT.zip"
    echo "$GODOT_SHA512  $cache/$GODOT.zip" | sha512sum -c --quiet
    python3 -m zipfile -e "$cache/$GODOT.zip" "$cache"
    chmod 755 "$godot"
    rm -f "$cache/$GODOT.zip"
  ); then
    echo "sim.sh: Godot could not be downloaded or did not match its checksum, so the simulation cannot run on this VM" >&2
    exit 1
  fi
fi
if [ "$render" = 1 ]; then
  echo "sim.sh: rendering on $(nproc) CPUs" >&2
  if ! { command -v xvfb-run && command -v ffmpeg; } >/dev/null; then
    sudo -n /opt/ph/install-sim-tools >&2 || true
  fi
  if ! { command -v xvfb-run && command -v ffmpeg; } >/dev/null; then
    echo "sim.sh: Xvfb and ffmpeg did not install, so this run writes metrics without a video" >&2
    render=0
  fi
fi
# Without a project in the working directory, Godot with a display opens its Project Manager over
# the scene.
printf '%s\n' 'config_version=5' '[display]' 'window/size/viewport_width=1280' \
  'window/size/viewport_height=720' '[rendering]' 'renderer/rendering_method="gl_compatibility"' > project.godot
# Godot can exit 0 after a script error, so success is the metrics file this run wrote.
rm -f "$out.json" "$out.avi"
if [ "$render" = 0 ]; then
  "$godot" --headless --script sim.gd -- "$config" "$out.json"
else
  rm -f "$out.mp4"
  LIBGL_ALWAYS_SOFTWARE=1 xvfb-run -a -s "-screen 0 1920x1080x24" \
    "$godot" --rendering-driver opengl3 --write-movie "$out.avi" --script sim.gd -- "$config" "$out.json"
  ffmpeg -loglevel error -y -i "$out.avi" -an -c:v libx264 -pix_fmt yuv420p -movflags +faststart "$out.mp4"
  rm -f "$out.avi"
fi
[ -s "$out.json" ] || { echo "sim.sh: the simulation wrote no metrics" >&2; exit 1; }
cat "$out.json"
