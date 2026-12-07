"""Checks that each research tool in the sandbox works, not just that it is installed. Run as the user
that runs the agent (ph), with the venv's python:

  /opt/ph/venv/bin/python smoke.py [OUT_DIR]

Prints one JSON line per check and exits 1 if any failed. Writes a rendered MuJoCo frame, a short
video and a Godot log to OUT_DIR (default /tmp/ph-smoke) as evidence.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

os.environ.setdefault("MUJOCO_GL", "osmesa")
os.environ.setdefault("PYOPENGL_PLATFORM", "osmesa")
OUT = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/ph-smoke")
OUT.mkdir(parents=True, exist_ok=True)
results = []


def check(name):
    def wrap(fn):
        t = time.monotonic()
        try:
            detail = fn()
            results.append({"check": name, "ok": True, "seconds": round(time.monotonic() - t, 2), "detail": detail})
        except Exception as e:  # report every failure, keep going
            results.append({"check": name, "ok": False, "seconds": round(time.monotonic() - t, 2),
                            "detail": f"{type(e).__name__}: {e}"})
        print(json.dumps(results[-1]), flush=True)
        return fn
    return wrap


@check("mujoco_step_and_render")
def _():
    import mujoco
    import numpy as np
    from PIL import Image
    xml = """<mujoco><worldbody><light pos="0 0 3"/><geom type="plane" size="2 2 .1"/>
      <body pos="0 0 1"><freejoint/><geom type="box" size=".1 .1 .1" rgba="1 0 0 1"/></body></worldbody></mujoco>"""
    m = mujoco.MjModel.from_xml_string(xml)
    d = mujoco.MjData(m)
    for _ in range(500):
        mujoco.mj_step(m, d)
    with mujoco.Renderer(m, 240, 320) as r:
        r.update_scene(d)
        frame = r.render()
    Image.fromarray(frame).save(OUT / "mujoco.png")
    assert frame.std() > 0, "blank frame"
    return {"version": mujoco.__version__, "box_z_after_1s": round(float(d.qpos[2]), 3), "frame": list(frame.shape)}


@check("gymnasium_hopper_rollout_video")
def _():
    import gymnasium as gym
    import imageio.v3 as iio
    env = gym.make("Hopper-v5", render_mode="rgb_array")
    obs, _ = env.reset(seed=0)
    frames, steps = [], 0
    for _ in range(200):
        obs, _, term, trunc, _ = env.step(env.action_space.sample())
        steps += 1
        if steps % 4 == 0:
            frames.append(env.render())
        if term or trunc:
            obs, _ = env.reset()
    env.close()
    iio.imwrite(OUT / "hopper.mp4", frames, fps=25)
    return {"version": gym.__version__, "steps": steps, "obs_dim": int(obs.shape[0]), "video_frames": len(frames)}


@check("mujoco_rollout_throughput")
def _():
    import gymnasium as gym
    env = gym.make("Hopper-v5")
    env.reset(seed=1)
    n, t = 5000, time.monotonic()
    for _ in range(n):
        _, _, term, trunc, _ = env.step(env.action_space.sample())
        if term or trunc:
            env.reset()
    return {"steps_per_second_one_core": int(n / (time.monotonic() - t)), "cores": os.cpu_count()}


@check("dm_control_suite")
def _():
    from dm_control import suite
    env = suite.load("cartpole", "swingup", task_kwargs={"random": 0})
    ts = env.reset()
    for _ in range(100):
        ts = env.step([0.0])
    return {"observations": sorted(ts.observation.keys())}


@check("torch_cpu")
def _():
    import torch
    a = torch.randn(512, 512)
    return {"version": torch.__version__, "matmul_ok": bool(torch.isfinite(a @ a).all()), "threads": torch.get_num_threads()}


@check("scientific_stack")
def _():
    import h5py, matplotlib, pandas, scipy, sklearn  # noqa: E401
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.plot([0, 1], [0, 1])
    plt.savefig(OUT / "plot.png")
    return {"scipy": scipy.__version__, "pandas": pandas.__version__, "sklearn": sklearn.__version__, "h5py": h5py.__version__}


@check("godot_headless_script")
def _():
    godot = shutil.which("godot")
    assert godot, "godot not on PATH"
    proj = OUT / "godot_proj"
    proj.mkdir(exist_ok=True)
    (proj / "project.godot").write_text('config_version=5\n[application]\nconfig/name="ph-smoke"\n')
    # A SceneTree script that runs a tiny physics-free simulation and quits: proves GDScript runs headless.
    (proj / "sim.gd").write_text(
        "extends SceneTree\n"
        "func _init():\n"
        "\tvar x := 0.0\n\tvar v := 1.0\n"
        "\tfor i in 100:\n\t\tv -= 9.8 * 0.01\n\t\tx += v * 0.01\n"
        "\tprint(\"PH_SMOKE x=%.4f\" % x)\n\tquit()\n")
    p = subprocess.run([godot, "--headless", "--path", str(proj), "--script", "sim.gd"],
                       capture_output=True, text=True, timeout=120)
    (OUT / "godot.log").write_text(p.stdout + p.stderr)
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("PH_SMOKE")), None)
    assert line, f"no output (exit {p.returncode}); see godot.log"
    version = subprocess.run([godot, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
    return {"version": version, "result": line}


@check("ffmpeg")
def _():
    out = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=30).stdout.splitlines()[0]
    return {"version": out}


@check("agent_harnesses")
def _():
    found = {t: bool(shutil.which(t)) for t in ("claude", "pi", "atelier", "python3", "ssh", "tar", "git", "uv", "node")}
    return found


ok = all(r["ok"] for r in results)
print(json.dumps({"summary": f"{sum(r['ok'] for r in results)}/{len(results)} checks passed", "out": str(OUT)}))
sys.exit(0 if ok else 1)
