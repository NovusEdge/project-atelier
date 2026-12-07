import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import {
  approve,
  editPlan,
  leadSessionQuery,
  type Plan,
  type PlanProposal,
  type PlanVersion,
  type SessionOut,
} from "../api/client";
import { PlanSection } from "../run/plan";
import { parsePlanEdit, proposalOf } from "./state";

/** The owner's edit in progress, and the version it started from. */
export type Draft = { base: number; text: string };

/** The latest plan version: approve it by its number, or save an edit as a new version. */
export function PlanPanel({ session, plan }: { session: SessionOut; plan: PlanVersion }) {
  // Held here, above the editor, so a version that arrives by polling does not drop an edit.
  const [draft, setDraft] = useState<Draft | null>(null);
  const waiting = plan.status === "proposed" && !session.archived;
  return (
    <section data-section="plan-to-approve" className="grid grid-cols-1 gap-6">
      <p className="label text-ink-3">
        Plan version {plan.version} · by the {plan.author} · {plan.status}
      </p>
      <PlanSection plan={plan.plan} kind={plan.plan.kind} />
      <PlannedExperiments experiments={plan.plan.experiments} />
      {plan.status === "approved" && plan.run_id && (
        <p className="confirm max-w-[72ch]">
          Approved.{" "}
          <a href={`#run-${plan.run_id}`} className="underline">
            Its run
          </a>{" "}
          is below.
        </p>
      )}
      {waiting && (
        <Approve sessionId={session.id} version={plan.version} hasDraft={draft !== null} />
      )}
      {waiting && (
        <PlanEditor sessionId={session.id} plan={plan} draft={draft} setDraft={setDraft} />
      )}
    </section>
  );
}

function PlannedExperiments({ experiments }: { experiments: Plan["experiments"] }) {
  return (
    <ul data-section="planned-experiments" className="grid grid-cols-1 gap-0">
      {experiments.map((experiment) => (
        <li key={experiment.id} className="row">
          <p>
            <span className="chip mr-3">{experiment.id}</span>
            {experiment.title}
            <span className="label ml-3 text-ink-3">
              tests {experiment.hypothesis_id}, measures {experiment.measures}
            </span>
          </p>
          <span className="label tabular-nums text-ink-3">
            about {experiment.est_gpu_minutes} GPU min
          </span>
        </li>
      ))}
    </ul>
  );
}

type ApproveProps = { sessionId: string; version: number; hasDraft: boolean };

/** Approval names the version on screen. An unsaved edit is not in it, so approval waits for the
 * owner to save the edit or discard it. */
export function Approve({ sessionId, version, hasDraft }: ApproveProps) {
  const queryClient = useQueryClient();
  const { queryKey } = leadSessionQuery(sessionId);
  const approval = useMutation({
    mutationFn: () => approve(sessionId, version),
    onSuccess: (next) => queryClient.setQueryData(queryKey, next),
    // A refusal most often means the session moved on, such as a newer version from the lead.
    onError: () => queryClient.invalidateQueries({ queryKey }),
  });
  return (
    <div data-section="approve" className="grid max-w-[72ch] grid-cols-1 gap-2">
      <button
        type="button"
        className="btn"
        disabled={approval.isPending || hasDraft}
        onClick={() => approval.mutate()}
      >
        Approve version {version}
      </button>
      <p className="label text-ink-3">
        {hasDraft
          ? "You have an unsaved edit, and approval would leave it out. Save it as a new version or discard it first."
          : "Approving freezes the pass rules and starts a run with this plan's limits."}
      </p>
      {approval.error && <p className="err">{approval.error.message}</p>}
    </div>
  );
}

type EditorProps = {
  sessionId: string;
  plan: PlanVersion;
  draft: Draft | null;
  setDraft: (draft: Draft | null) => void;
};

/** The plan as JSON, for the owner to edit. Saving adds a version that supersedes the one shown. */
export function PlanEditor({ sessionId, plan, draft, setDraft }: EditorProps) {
  const queryClient = useQueryClient();
  const [problem, setProblem] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (proposal: PlanProposal) => editPlan(sessionId, proposal),
    onSuccess: (next) => {
      queryClient.setQueryData(leadSessionQuery(sessionId).queryKey, next);
      setDraft(null);
    },
  });
  const text = draft?.text ?? JSON.stringify(proposalOf(plan.plan), null, 2);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const edit = parsePlanEdit(text);
    if ("problem" in edit) {
      setProblem(edit.problem);
      return;
    }
    setProblem(null);
    save.mutate(edit.plan);
  };
  const shown = problem ?? save.error?.message;
  return (
    <details data-section="edit-plan" className="grid grid-cols-1 gap-2">
      <summary className="linkish">Edit this plan</summary>
      <form onSubmit={submit} className="grid grid-cols-1 gap-2 pt-4">
        {draft && draft.base !== plan.version && (
          <p className="err">
            Version {plan.version} arrived while you edited version {draft.base}. Saving makes your
            edit the newest version, in place of version {plan.version}.
          </p>
        )}
        <textarea
          className="input font-mono text-[14px]"
          aria-label="The plan as JSON"
          rows={18}
          spellCheck={false}
          value={text}
          onChange={(event) =>
            setDraft({ base: draft?.base ?? plan.version, text: event.target.value })
          }
        />
        <button type="submit" className="btn" disabled={save.isPending}>
          Save as a new version
        </button>
        {draft && (
          <button type="button" className="btn light" onClick={() => setDraft(null)}>
            Discard my edit
          </button>
        )}
        {shown && <p className="err">{shown}</p>}
      </form>
    </details>
  );
}
