"""A session's plans, and the run an approved plan starts."""

from datetime import datetime
from uuid import uuid4

from pydantic_ai import ModelRetry
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import gate, picker, tracks
from app.db import get_engine
from app.llm import LOWER_IS_BETTER, SHARES_PER_GPU, PlanDraft, PlanProposal, check_draft
from app.models import EventRow, PlanRow, ReadRow, RunRow, SessionRow
from app.schemas import Limits, Plan, PlannedTrack, PlannedVm

# Two runs share the one GPU box and the Boat account.
MAX_CONCURRENT_RUNS = 2
# A run may use 20% more GPU time than its plan estimates, plus one minute. The estimate is the
# lead's guess, and the minute is a floor: scoring alone runs on the GPU.
GPU_HEADROOM = tracks.GPU_HEADROOM
GPU_SLACK_SECONDS = 60


def default_compute(draft: PlanDraft) -> tuple[list[PlannedVm], list[PlannedTrack]]:
    """One VM and one track that runs every experiment on the whole GPU: what a plan that names no
    compute gets, and what a run was before tracks."""
    vm = PlannedVm(id="V1", reason="The plan named no compute: one VM holds its one track.")
    track = PlannedTrack(
        id="T1",
        title="The whole plan",
        brief="Run every experiment of the plan.",
        experiments=[e.id for e in draft.experiments],
        vm="V1",
        cpus=3,
        memory_gb=6,
        gpu_shares=SHARES_PER_GPU,
        reason="The plan named no compute: one track runs every experiment on the whole GPU.",
    )
    return [vm], [track]


def to_plan(draft: PlanDraft, kind: str = "explore") -> Plan:
    seconds = 60 * sum(e.est_gpu_minutes for e in draft.experiments)
    vms, tracks = (draft.vms, draft.tracks) if draft.tracks else default_compute(draft)
    return Plan(
        kind=kind,
        intent=draft.intent,
        hypotheses=draft.hypotheses,
        experiments=draft.experiments,
        # An explore plan may still arrive with rules, from the lead or the owner. They are dropped.
        pass_rules=draft.pass_rules if kind == "test" else [],
        vms=vms,
        tracks=tracks,
        limits=Limits(gpu_budget_seconds=round(GPU_HEADROOM * seconds) + GPU_SLACK_SECONDS),
    )


def needs_gpu(plan: dict) -> bool:
    """Whether an approved plan gives any track a GPU share, which is what starts the GPU box."""
    return any(t.get("gpu_shares", 0) > 0 for t in plan.get("tracks", []))


def start_run(s: Session, session: SessionRow, plan: dict, at: datetime) -> str:
    """Adds the run of an approved plan and its approval event. The caller commits, then starts
    the run's workflow."""
    frozen = Plan.model_validate(plan)
    run_id = uuid4().hex[:12]
    s.add(
        RunRow(
            id=run_id,
            project_id=session.project_id,
            session_id=session.id,
            question=frozen.intent,
            plan=plan,
            status="starting",
            gpu_budget_seconds=frozen.limits.gpu_budget_seconds,
        )
    )
    s.flush()  # the mappers have no relationship(), so only a flush puts the run before its event
    message = "The plan is approved and its pass rules are frozen."
    # Sequence 0: the tracks' own events start at 1, so this one cannot collide with them, and it
    # is written before the workflow that starts the VMs.
    s.add(
        EventRow(
            run_id=run_id,
            source="run",
            seq=0,
            ts=at,
            payload={
                "type": "approved",
                "message": message if frozen.rules_sha256 else "The plan is approved.",
                "approved_at": plan["approved_at"],
                "rules_sha256": frozen.rules_sha256,
                "harness_version": tracks.harness_version(),
            },
        )
    )
    tracks.create_compute(s, run_id, plan)
    return run_id


class PlanProblems(ValueError):  # noqa: N818 - it names the problems a plan has, not an error
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def citable(s: Session, project_id: str) -> set[str]:
    """Sources some lead of the project read past section 0, the title and abstract."""
    query = (
        select(ReadRow.source_id)
        .join(SessionRow, SessionRow.id == ReadRow.session_id)
        .where(SessionRow.project_id == project_id, ReadRow.section > 0)
        .distinct()
    )
    return set(s.scalars(query))


def latest(s: Session, session_id: str) -> PlanRow | None:
    query = select(PlanRow).where(PlanRow.session_id == session_id).order_by(PlanRow.version.desc())
    return s.scalars(query.limit(1)).first()


def waiting(s: Session, session_id: str) -> PlanRow | None:
    row = latest(s, session_id)
    return row if row is not None and row.status == "proposed" else None


def claim(s: Session, plan_id: int) -> bool:
    """Marks a waiting version approved. Of two approvals at the same moment only one gets True,
    and only that one may start a run: a project can hold several runs, so nothing else stops a
    second."""
    claimed = s.execute(
        update(PlanRow)
        .where(PlanRow.id == plan_id, PlanRow.status == "proposed")
        .values(status="approved")
    )
    if claimed.rowcount != 1:
        s.expire_all()  # the loser's loaded copy of the plan predates the winner's commit
        return False
    return True


def _add_version(s: Session, session_id: str, body: dict, author: str) -> PlanRow:
    # The row lock orders this against other proposals and against approval, so two versions
    # never share a number and an approval sees the version that waits.
    s.get(SessionRow, session_id, with_for_update=True)
    version = (
        s.scalar(select(func.max(PlanRow.version)).where(PlanRow.session_id == session_id)) or 0
    ) + 1
    s.execute(
        update(PlanRow)
        .where(PlanRow.session_id == session_id, PlanRow.status == "proposed")
        .values(status="superseded")
    )
    row = PlanRow(
        session_id=session_id,
        version=version,
        body={**body, "version": version},
        author=author,
        status="proposed",
    )
    s.add(row)
    s.flush()
    return row


def agent_problems(tracks: list) -> list[str]:
    """A pi track must name a Verda model the node offers; a Claude Code track names none."""
    offered = sorted(c.id for c in picker.choices() if c.provider == "verda")
    problems = []
    for t in tracks:
        if t.harness == "pi" and t.model not in offered:
            names = ", ".join(offered) or "no model: the node has no Verda key"
            problems.append(f"{t.id}: a pi track names one of {names}")
        if t.harness == "claude" and t.model is not None:
            problems.append(
                f"{t.id}: a Claude Code track runs the node's agent model; leave its model empty"
            )
    return problems


def propose(s: Session, session_id: str, proposal: PlanProposal, author: str) -> PlanRow:
    """Validates a plan against the project's reading list and adds it as the version waiting
    for approval. The caller commits."""
    project_id = s.get(SessionRow, session_id).project_id
    problems = check_draft(proposal, citable(s, project_id), proposal.kind) + agent_problems(
        proposal.tracks
    )
    if problems:
        raise PlanProblems(problems)
    body = to_plan(proposal, proposal.kind).model_dump(mode="json")
    return _add_version(s, session_id, body, author)


def propose_as_lead(session_id: str, proposal: PlanProposal) -> str:
    with Session(get_engine()) as s:
        try:
            row = propose(s, session_id, proposal, "lead")
        except PlanProblems as e:
            raise ModelRetry("Fix these and propose again: " + "; ".join(e.problems)) from e
        s.commit()
        return (
            f"Plan version {row.version} is saved and waits for the owner's approval. Tell the "
            "owner what it tests, what it costs and why."
        )


def test_from(s: Session, run: RunRow) -> PlanRow:
    """A test plan in the run's session, drafted from what the explore run measured. Rules the
    formula cannot draft are left out, and approval refuses the plan until someone writes them."""
    plan = run.plan
    if run.status != "done" or plan.get("kind", "explore") != "explore":
        raise PlanProblems(["only a finished explore run can be followed by a test run"])
    metrics = ((run.findings or {}).get("provenance") or {}).get("metrics") or []
    body = {
        **plan,
        "kind": "test",
        "pass_rules": gate.draft_rules(plan, metrics, LOWER_IS_BETTER),
        "approved_at": None,
        "rules_sha256": None,
    }
    return _add_version(s, run.session_id, body, "owner")
