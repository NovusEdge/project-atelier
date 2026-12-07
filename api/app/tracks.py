"""A run's tracks and VMs: the rows approval writes from the plan, and the slice of the plan
each track carries out."""

import functools
import hashlib
import io
import json
import re
import secrets
import tarfile
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import gate, llm
from app.config import get_settings
from app.models import RequestRow, RunRow, TrackRow, VmRow
from app.schemas import PlannedTrack
from app.sources import sections

LIVE = ("wanted", "starting", "running", "stopping")
HARNESS = Path(__file__).resolve().parents[2] / "harness"
# T<n>'s workspace numbers its jobs, and its web searches (W ids), from JOB_SEQ_STEP * (n - 1) + 1:
# the evidence gate keys a run's jobs by id and the combined report cites both, so two tracks must
# never both have a J1 or a W1.
JOB_SEQ_STEP = 1000
UNPLANNED = re.compile(r"(T[0-9]+)E[0-9]+")
HARNESS_FILES = ("atelier", "run.sh", "guard", "settings.json")


def plan_slice(plan: dict, track: dict) -> dict:
    """The plan as one track's workspace holds it: the track's experiments, the hypotheses they
    test and their pass rules. Each track is gated on its slice, so it answers only for its own
    hypotheses. The slice's rules hash is of its own rules: the gate in the workspace checks the
    rules against the hash beside them."""
    mine = set(track["experiments"])
    experiments = [e for e in plan["experiments"] if e["id"] in mine]
    tested = {e["hypothesis_id"] for e in experiments}
    rules = [r for r in plan.get("pass_rules") or [] if r["experiment"] in mine]
    return {
        **plan,
        "hypotheses": [h for h in plan["hypotheses"] if h["id"] in tested],
        "experiments": experiments,
        "pass_rules": rules,
        "rules_sha256": gate.verify.verdicts.rules_hash(rules) if rules else None,
        "vms": [v for v in plan.get("vms") or [] if v["id"] == track["vm"]],
        "tracks": [track],
    }


def unplanned_owner(experiment: str) -> str | None:
    """The track an unplanned experiment's id names: T2E1 is T2's. atelier deviate allows only
    such ids, so two tracks never hold the same one."""
    found = UNPLANNED.fullmatch(experiment)
    return found[1] if found else None


def owned_experiments(track: TrackRow, events: list[dict]) -> set[str]:
    """The experiment ids a track may report on: its slice and the unplanned experiment it
    proposed under its own name. Another track's planned or proposed id is never owned, so two
    tracks' records cannot carry the same experiment."""
    proposed = {e.get("experiment_id") for e in events if e.get("type") == "deviation"}
    return {e["id"] for e in track.plan["experiments"]} | {
        e for e in proposed if e and unplanned_owner(e) == track.id
    }


def create_compute(s: Session, run_id: str, plan: dict) -> None:
    """Writes the approved plan's VMs and tracks as planned. The caller has flushed the run."""
    for vm in plan.get("vms") or []:
        s.add(VmRow(run_id=run_id, id=vm["id"], size=vm["size"], reason=vm["reason"]))
    for track in plan.get("tracks") or []:
        s.add(_row(run_id, track, plan_slice(plan, track)))


def _agent_model(planned: dict) -> str:
    """The model a track's agent calls, as its gateway route names it: the node's AGENT_MODEL for
    Claude Code, the model of a pi track's picker choice ("verda:glm-5-4" calls glm-5-4)."""
    if planned.get("harness") == "pi":
        return planned["model"].partition(":")[2]
    return get_settings().agent_model


def pi_models(run_id: str, track: TrackRow) -> bytes:
    """pi's models.json: one provider, the gateway's OpenAI-shaped route for the run, keyed with
    the track's token, which pi reads from the environment at each call."""
    provider = {
        "baseUrl": f"{get_settings().public_base_url}/api/runs/{run_id}/llm/openai/v1",
        "api": "openai-completions",
        "apiKey": "$PH_RUN_TOKEN",
        "models": [{"id": track.model}],
    }
    return json.dumps({"providers": {"atelier": provider}}, indent=1).encode()


def _row(run_id: str, planned: dict, piece: dict) -> TrackRow:
    return TrackRow(
        run_id=run_id,
        id=planned["id"],
        title=planned["title"],
        vm=planned["vm"],
        cpus=planned["cpus"],
        memory_gb=planned["memory_gb"],
        gpu_shares=planned["gpu_shares"],
        harness=planned["harness"],
        model=_agent_model(planned),
        plan=piece,
        token=secrets.token_hex(24),
    )


def free(s: Session, run_id: str, vm_id: str) -> tuple[float, int]:
    """The CPUs and GB of a VM that its tracks, other than ended ones, leave."""
    cpus, gb = llm.workspace_capacity(s.get(VmRow, (run_id, vm_id)).size)
    held = s.scalars(
        select(TrackRow).where(
            TrackRow.run_id == run_id, TrackRow.vm == vm_id, TrackRow.status != "ended"
        )
    )
    for t in held:
        cpus, gb = cpus - t.cpus, gb - t.memory_gb
    return cpus, gb


def held_shares(s: Session, run_id: str, besides: str | None = None) -> int:
    """The GPU shares the run's tracks that have not ended hold, those of `besides` left out."""
    query = select(func.coalesce(func.sum(TrackRow.gpu_shares), 0)).where(
        TrackRow.run_id == run_id, TrackRow.status != "ended"
    )
    if besides is not None:
        query = query.where(TrackRow.id != besides)
    return s.scalar(query)


def _number(ids) -> int:
    # An unplanned experiment (T1E2) is in a namespace of its own and takes no number here.
    return max([int(i[1:]) for i in ids if i[1:].isdigit()] + [0]) + 1


def next_ids(s: Session, run: RunRow) -> dict[str, str]:
    """The next free track, hypothesis and experiment ids of the run, across its plan, the tracks
    added since, the new tracks waiting for the owner, and the experiments the run has run. The
    track id is T7 once six are taken: the caller refuses it, and add_track refuses a seventh."""
    rows = list(s.scalars(select(TrackRow).where(TrackRow.run_id == run.id)))
    used = {
        "T": {t.id for t in rows},
        "H": {h["id"] for h in run.plan["hypotheses"]},
        "E": {e["id"] for e in run.plan["experiments"]} | {x["id"] for x in run.experiments or []},
    }
    pieces = [t.plan for t in rows]
    asked = s.scalars(
        select(RequestRow.detail).where(
            RequestRow.run_id == run.id, RequestRow.kind == "track", RequestRow.status == "waiting"
        )
    )
    for d in asked:
        used["T"].add(d["track"]["id"])
        pieces.append({"hypotheses": [d["hypothesis"]], "experiments": [d["experiment"]]})
    for piece in pieces:
        used["H"] |= {h["id"] for h in piece["hypotheses"]}
        used["E"] |= {e["id"] for e in piece["experiments"]}
    return {k: f"{k}{_number(ids)}" for k, ids in used.items()}


# A run's GPU budget is 1.2 times its experiments' estimates, so a track's approval adds the same.
GPU_HEADROOM = 1.2


def _room(s: Session, run: RunRow, planned: dict) -> str | None:
    vm = s.get(VmRow, (run.id, planned["vm"]))
    if vm is None or vm.state in ("failed", "closing", "closed"):
        return f"{planned['vm']} takes no new track"
    cpus, gb = free(s, run.id, planned["vm"])
    if planned["cpus"] > cpus or planned["memory_gb"] > gb:
        return f"{planned['vm']} has {cpus:g} CPUs and {gb} GB free"
    held = held_shares(s, run.id)
    if held + planned["gpu_shares"] > llm.SHARES_PER_GPU:
        return f"the box has {llm.SHARES_PER_GPU} GPU shares at once, and the tracks hold {held}"
    return None


def add_track(s: Session, run: RunRow, detail: dict) -> str | None:
    """Writes an approved new track as planned, for the lead to start, and grows the run's plan
    with it, its hypothesis and its experiment: the run's report, the GPU box's ownership of the
    experiment and the approved shares all read the plan. The track's slice holds the one
    hypothesis and experiment it was proposed with, beside the plan's intent and limits. Returns
    why it cannot be added, or None."""
    count = s.scalar(select(func.count()).select_from(TrackRow).where(TrackRow.run_id == run.id))
    if count >= llm.MAX_TRACKS:
        return f"the run has its {llm.MAX_TRACKS} tracks"
    try:
        planned = PlannedTrack(**detail["track"]).model_dump(mode="json")  # the plan's own schema
    except ValidationError as e:
        return f"the plan's schema refuses the track: {e.errors()[0]['loc']} {e.errors()[0]['msg']}"
    why = _room(s, run, planned)
    if why:
        return why
    grown = {
        **run.plan,
        "hypotheses": [*run.plan["hypotheses"], detail["hypothesis"]],
        "experiments": [*run.plan["experiments"], detail["experiment"]],
        "tracks": [*(run.plan.get("tracks") or []), planned],
    }
    s.add(_row(run.id, planned, plan_slice(grown, planned)))
    run.plan = grown
    run.gpu_budget_seconds += round(GPU_HEADROOM * 60 * detail["experiment"]["est_gpu_minutes"])
    return None


def gpu_key_file(key: str) -> str:
    """The key as OpenSSH reads it. .env loaders strip the final newline, and without it ssh
    fails with 'Load key ...: error in libcrypto'."""
    return key.strip() + "\n"


def listed_sources(sources: list[dict], papers: dict[str, str]) -> list[dict]:
    """The reading list as a workspace gets it: each source with how many sections it has, and
    without its quote, which is paper text."""
    return [
        {
            **{k: v for k, v in src.items() if k != "quote"},
            "sections": len(sections(papers.get(src["id"], ""))),
        }
        for src in sources
    ]


def agent_env(run: RunRow, track: TrackRow) -> dict[str, str]:
    """The environment the track's container gets. It holds no provider key: Claude Code reaches
    Anthropic through the API's model gateway with the track's token, and every model setting
    names the track's model, because the gateway refuses any other."""
    st = get_settings()
    model = track.model
    return {
        "PH_RUN_ID": run.id,
        "PH_TRACK": track.id,
        "PH_HARNESS": track.harness,
        "PH_GPU_KEY": "/opt/ph/gpu-key",
        "PH_MODEL": model,
        "PH_MAX_TURNS": str(st.agent_max_turns),
        "PH_API_URL": st.public_base_url,
        "PH_RUN_TOKEN": track.token,
        "HOME": "/home/ph",
        "ANTHROPIC_BASE_URL": f"{st.public_base_url}/api/runs/{run.id}/llm/anthropic",
        "ANTHROPIC_AUTH_TOKEN": track.token,
        "ANTHROPIC_MODEL": model,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
        "CLAUDE_CODE_SUBAGENT_MODEL": model,
        # Telemetry, error reports and update checks would leave the workspace some other way.
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_TELEMETRY": "1",
    }


def env_file(env: dict[str, str]) -> bytes:
    """docker run --env-file's format, one KEY=value a line, taken literally: a newline in a value
    would start a variable of the value's choosing."""
    if any("\n" in value for value in env.values()):
        raise ValueError("an environment value holds a newline")
    return "".join(f"{k}={v}\n" for k, v in env.items()).encode()


@functools.cache
def _template() -> bytes:
    return (HARNESS / "BRIEF.md").read_bytes()


def brief(question: str, track: TrackRow) -> str:
    text = _template().decode()
    planned = track.plan["tracks"][0]
    return (
        text.replace("{question}", question)
        .replace("{track}", f"{track.id}, {track.title}")
        .replace("{track_brief}", planned["brief"])
    )


def _tar(files: dict[str, tuple[bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, (data, mode) in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@functools.cache
def _shipped() -> dict[str, tuple[bytes, int]]:
    """The files every workspace gets alike, at their place in the bundle, with their mode: the
    harness, the evidence gate and the experiment templates. A track's brief, plan and
    environment are its own and are not among them. Read once per process and shared: callers
    that add files copy the dict first."""
    files = {f"opt/{name}": ((HARNESS / name).read_bytes(), 0o755) for name in HARNESS_FILES}
    for f in sorted(gate.VERIFY_DIR.glob("*.py")):
        if not f.name.startswith("test_") and f.name != "conftest.py":
            files[f"opt/verify/{f.name}"] = (f.read_bytes(), 0o644)
    for f in sorted((HARNESS / "templates").iterdir()):
        files[f"work/templates/{f.name}"] = (f.read_bytes(), 0o644)
    return files


@functools.cache
def harness_version() -> str:
    """One sha256 over the name, size and bytes of each file of _shipped and of the BRIEF.md
    template, in name order: the harness a run's approval event, and its published bundle, name.
    Hashed from the same one-time read that bundle ships, so the version names the bytes every
    workspace receives. The template is hashed because a change to the instructions must change
    the version; a track's rendered brief differs per track and is not."""
    hashed = {**_shipped(), "BRIEF.md.template": (_template(), 0)}
    digest = hashlib.sha256()
    for name, (data, _) in sorted(hashed.items()):
        digest.update(f"{name}\0{len(data)}\0".encode())
        digest.update(data)
    return digest.hexdigest()


def bundle(run: RunRow, track: TrackRow, sources: list[dict], papers: dict[str, str]) -> bytes:
    """One gzip tar for a track's workspace (workspaces.start unpacks it): opt/ becomes /opt/ph,
    read only, with the harness, the evidence gate and the GPU box's key; work/ becomes /work,
    with the brief, the track's slice of the plan, the reading list and the templates; env is the
    container's environment. No paper text goes in: an agent reads a source through atelier read."""
    st = get_settings()
    files = dict(_shipped())
    key = gpu_key_file(st.gpu_ssh_private_key.get_secret_value()).encode()
    files["opt/gpu-key"] = (key, 0o600)
    if track.harness == "pi":
        files["opt/pi-models.json"] = (pi_models(run.id, track), 0o644)
    files["work/BRIEF.md"] = (brief(run.question, track).encode(), 0o644)
    files["work/plan.json"] = (json.dumps(track.plan, indent=1).encode(), 0o644)
    listed = listed_sources(sources, papers)
    files["work/sources.json"] = (json.dumps(listed, indent=1).encode(), 0o644)
    first_job = JOB_SEQ_STEP * (int(track.id[1:]) - 1)
    files["work/.job_seq"] = (str(first_job).encode(), 0o644)
    files["work/.web_seq"] = (str(first_job).encode(), 0o644)
    files["env"] = (env_file(agent_env(run, track)), 0o600)
    return _tar(files)
