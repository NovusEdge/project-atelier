import type { Plan, PlanProposal, RunSummary, Said, SessionOut } from "../api/client";

/** How often a live view asks again while the lead works or a run is in progress. */
export const LIVE_MS = 3000;
// A run's report reaches the session's inbox a moment after the run settles, and opens a turn of
// its own. An idle session is still asked now and then, so that turn is not missed.
const IDLE_MS = 30_000;

export function isLive(run: Pick<RunSummary, "status"> | undefined): boolean {
  return run?.status === "starting" || run?.status === "running";
}

export function sessionPollMs(session: SessionOut | undefined): number {
  const busy = session !== undefined && (session.working || session.runs.some(isLive));
  return busy ? LIVE_MS : IDLE_MS;
}

/** The lines some turn has taken, in order, and the ones waiting for the lead's next turn. */
export function splitConversation(lines: Said[]): { taken: Said[]; waiting: Said[] } {
  const isTaken = (line: Said) => typeof line.turn === "number";
  return { taken: lines.filter(isTaken), waiting: lines.filter((line) => !isTaken(line)) };
}

/** The part of a plan the owner edits: what PUT /api/sessions/{id}/plan takes. The API derives
 * the limits from the experiments' estimates and sets the approval fields itself. */
export function proposalOf(plan: Plan): PlanProposal {
  const { intent, hypotheses, experiments, pass_rules, kind, vms, tracks } = plan;
  return { intent, hypotheses, experiments, pass_rules, kind, vms, tracks };
}

/** The owner's edit of a plan, or why it cannot be sent. The API checks the rest. */
export function parsePlanEdit(text: string): { plan: PlanProposal } | { problem: string } {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch (error) {
    return { problem: `The plan is not valid JSON: ${(error as Error).message}` };
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return { problem: "The plan must be one JSON object." };
  }
  return { plan: parsed as PlanProposal };
}
