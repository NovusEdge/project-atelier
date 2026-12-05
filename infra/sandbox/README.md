# Sandbox research toolchain

Every track runs in one Boat VM (Ubuntu 24.04, 4 CPU, 7 GB, no GPU). These files turn Boat's base image
into the research image: physics simulation, a game engine, the scientific stack and both agent harnesses.

| File | What it does |
|---|---|
| `research-tools.sh` | Run as root. Installs the toolchain (below). Idempotent; about 5 minutes |
| `smoke.py` | Run as the agent's user with `/opt/ph/venv/bin/python`. Proves each tool works: renders a MuJoCo frame, records a Hopper rollout video, steps dm_control, runs torch, runs a GDScript headless. JSON per check, exit 1 on any failure |
| `boat_vm.py` | A small Boat CLI (create, exec, upload, run-detached, get, delete) for building and checking the image |

## What is installed

- `/opt/ph/venv`, first on every user's PATH: `mujoco`, `gymnasium[mujoco]`, `dm_control`, CPU `torch`,
  `numpy`, `scipy`, `pandas`, `scikit-learn`, `matplotlib`, `h5py`, `imageio[ffmpeg]`, `pillow`, `jupyterlab`.
- Godot 4.7.2 at `/opt/godot/godot` (`godot` on PATH). Run it with `--headless`.
- `pi` 1.7.0 (npm), next to Boat's `claude`.
- OSMesa, EGL, GLFW and Xvfb. `MUJOCO_GL=osmesa` is set for login and non-login shells, because the VM has no GPU.

GPU training does not happen here: agents send it to the GPU pool with `ph gpu` (see `infra/gpu/`).

## Build the image

```bash
B="uv run --with 'python-dotenv[cli]' dotenv -f api/.env run -- uv run --with httpx python infra/sandbox/boat_vm.py"
SID=$(eval $B create --ttl 3600)
eval $B upload $SID infra/sandbox/research-tools.sh /opt/ph-setup/research-tools.sh
eval $B upload $SID infra/sandbox/smoke.py /opt/ph-setup/smoke.py
eval $B run-detached $SID "'bash /opt/ph-setup/research-tools.sh'" /opt/ph-setup/install.log
eval $B exec $SID "'tail -3 /opt/ph-setup/install.log'"          # until "research-tools: done" / "exit 0"
eval $B exec $SID "'sudo -u user -H bash -lc \"/opt/ph/venv/bin/python /opt/ph-setup/smoke.py\"'" --timeout 300
```

Then run `harness/bootstrap.sh` and save the VM as the snapshot named in `BOAT_BASE_SNAPSHOT`.

Measured on Boat (3 Dec): 9/9 checks pass; Hopper-v5 steps at about 13,800 steps/s on one core;
a 200-step rollout with a 50-frame video takes 3 s.
