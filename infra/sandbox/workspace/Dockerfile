# The workspace image: one container per track on a sandbox VM. The harness (atelier, run.sh, the
# evidence gate) is not in it: each run mounts its own at /opt/ph, so a harness change never
# rebuilds the image. Layers run from what changes least to what changes most.
FROM node:24.23.0-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f
ENV DEBIAN_FRONTEND=noninteractive
# Xvfb, Mesa and ffmpeg: Godot renders the cart-pole video with its OpenGL renderer on the CPU.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean && apt-get update -qq && \
    apt-get install -y -qq --no-install-recommends \
      python3 git openssh-client ca-certificates curl jq procps unzip \
      xvfb xauth libgl1 libgl1-mesa-dri libglx-mesa0 libfontconfig1 libxcursor1 libxinerama1 \
      libxrandr2 libxi6 ffmpeg
# The build harness/templates/sim.sh names, checked against the SHA-512 it pins.
RUN curl -fsSL -o /tmp/godot.zip \
      https://github.com/godotengine/godot/releases/download/4.7-stable/Godot_v4.7-stable_linux.x86_64.zip && \
    echo "b639ca9c1ddea39bb3df89bd5283a51ca6047467abe6b25e9436566f2b2082ede633025073989ecf39c7d5d3c2493d80ea13e3af6dd5e261bbf89e462d6d2214  /tmp/godot.zip" \
      | sha512sum -c --quiet && \
    unzip -q /tmp/godot.zip -d /opt/godot && rm /tmp/godot.zip && \
    ln -s /opt/godot/Godot_v4.7-stable_linux.x86_64 /usr/local/bin/godot
RUN --mount=type=cache,target=/root/.npm \
    npm install -g --no-fund --no-audit \
      @anthropic-ai/claude-code@2.1.337 @earendil-works/pi-coding-agent@1.8.0
# Claude Code refuses --dangerously-skip-permissions as root, so the agent and the API's reads of
# a track's files run as ph. /opt/ph is mounted per run; the link resolves once it is.
RUN useradd --uid 1001 --create-home --shell /bin/bash ph && \
    ln -s /opt/ph/atelier /usr/local/bin/atelier
ENV GODOT_SILENCE_ROOT_WARNING=1
WORKDIR /work
