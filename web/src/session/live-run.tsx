import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import {
  answerRequest,
  draftTestRun,
  type Findings,
  leadSessionQuery,
  type RunDetail,
  runEventsQuery,
  runQuery,
  type SessionOut,
} from "../api/client";
import { citeAnchor } from "../bundle/cites";
import { FindingsSection } from "../run/findings";
import { num, seconds, when } from "../run/format";
import { PollError } from "./manage";
import { isLive, LIVE_MS } from "./state";

const SHOWN_EVENTS = 10;

/**
 * One run of the session as the node reports it, asked again while it is in progress. The run
 * page replays a bundle, and the API writes no bundle for a run yet, so this shows the API's own
 * view of the run and derives nothing from its events.
 */
export function LiveRun({ runId }: { runId: string }) {
  const run = useQuery(runQuery(runId));
  if (run.isPending) return <p className="label text-ink-3">Asking the node for run {runId}</p>;
  if (!run.data) return <p className="err">{run.error?.message}</p>;
  // A failed poll keeps the data it had, so the panel stays and the error is one line above it.
  return (
    <>
      <PollError error={run.isRefetchError ? run.error : null} />
      <RunPanel run={run.data} />
    </>
  );
}

function RunPanel({ run }: { run: RunDetail }) {
  const live = isLive(run);
  return (
    <section id={`run-${run.id}`} data-section="run" className="grid grid-cols-1 gap-6">
      <header className="grid grid-cols-1 gap-2">
        <p className="label text-ink-3">
          {run.plan.kind === "test" ? "Test run" : "Explore run"} · started {when(run.started_at)} ·
          GPU {seconds(run.gpu_seconds)} of {seconds(run.gpu_budget_seconds)}
        </p>
        <h2 className="text-3xl wrap-anywhere">{run.question}</h2>
        <p>
          <span className={live ? "chip on" : "chip"}>
            {live && <span className="dot" />}
            {run.status}
          </span>
          {run.stalled && <span className="err ml-3">No event for several minutes</span>}
        </p>
        {run.failure && (
          <p className="err">
            Failed at {run.failure.stage} ({run.failure.service}): {run.failure.message}
          </p>
        )}
      </header>
      <RunRequests run={run} />
      <RunCompute run={run} />
      <RunBoard run={run} />
      <RunExperiments run={run} />
      <RunEvents runId={run.id} live={live} />
      {run.findings && <RunFindings run={run} findings={run.findings} />}
      {run.status === "done" && run.plan.kind === "explore" && <DraftTest run={run} />}
    </section>
  );
}

const SHOWN_POSTS = 20;

function RunRequests({ run }: { run: RunDetail }) {
  const queryClient = useQueryClient();
  const answer = useMutation({
    mutationFn: ({ id, approve }: { id: number; approve: boolean }) =>
      answerRequest(run.id, id, approve),
    onSuccess: async (next) => {
      // A poll in flight started before the answer would land after it and show the request waiting again.
      await queryClient.cancelQueries({ queryKey: runQuery(run.id).queryKey });
      queryClient.setQueryData(runQuery(run.id).queryKey, next);
    },
  });
  if (run.requests.length === 0) return null;
  return (
    <section data-section="run-requests" className="grid grid-cols-1 gap-3">
      <h3 className="text-xl">Asked of you</h3>
      <ul className="grid grid-cols-1 gap-3">
        {run.requests.map((request) => (
          <li key={request.id} className="grid grid-cols-1 gap-1">
            <div className="row">
              <span className="text-[15px] wrap-anywhere">{`R${request.id}: ${request.what}`}</span>
              <span className={request.status === "waiting" ? "chip on" : "chip"}>
                {request.status}
              </span>
            </div>
            <p className="label text-ink-3 wrap-anywhere">{`Reason: ${request.reason}`}</p>
            {request.status === "waiting" && (
              <div className="flex flex-wrap gap-3">
                <button
                  type="button"
                  className="btn"
                  aria-label={`Approve R${request.id}`}
                  disabled={answer.isPending}
                  onClick={() => answer.mutate({ id: request.id, approve: true })}
                >
                  Approve
                </button>
                <button
                  type="button"
                  className="btn"
                  aria-label={`Refuse R${request.id}`}
                  disabled={answer.isPending}
                  onClick={() => answer.mutate({ id: request.id, approve: false })}
                >
                  Refuse
                </button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {answer.error && <p className="err wrap-anywhere">{answer.error.message}</p>}
    </section>
  );
}

function RunBoard({ run }: { run: RunDetail }) {
  if (run.board.length === 0) return null;
  return (
    <section data-section="run-board" className="grid grid-cols-1 gap-3">
      <h3 className="text-xl">Board</h3>
      <ol className="grid grid-cols-1 gap-0">
        {run.board.slice(-SHOWN_POSTS).map((post) => (
          <li key={post.id} className="row">
            <span className="text-[15px] wrap-anywhere whitespace-pre-wrap">{post.text}</span>
            <span className="label text-ink-3 wrap-anywhere">
              {`${post.id} · ${post.track ?? "lead"}${post.to ? ` to ${post.to}` : ""} · ${post.kind}${post.name ? ` ${post.name}` : ""}${post.answer ? `, ${post.answer}` : ""}`}
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}

function RunCompute({ run }: { run: RunDetail }) {
  if (run.vms.length === 0 && run.tracks.length === 0) return null;
  return (
    <section data-section="run-compute" className="grid grid-cols-1 gap-3">
      <h3 className="text-xl">Compute</h3>
      <ul className="grid grid-cols-1 gap-0">
        {run.vms.map((vm) => (
          <li key={vm.id} className="row">
            <p>
              <span className="chip mr-3">{vm.id}</span>
              {`${vm.size} VM`}
            </p>
            {vm.error && <span className="err wrap-anywhere">{vm.error}</span>}
            <span className={vm.state === "open" ? "chip on" : "chip"}>{vm.state}</span>
          </li>
        ))}
        {run.tracks.map((track) => (
          <li key={track.id} className="grid grid-cols-1 gap-0">
            <div className="row">
              <p className="wrap-anywhere">
                <span className="chip mr-3">{track.id}</span>
                {track.title}
              </p>
              <span className="label tabular-nums text-ink-3">
                {`on ${track.vm} · ${track.cpus} CPUs, ${track.memory_gb} GB, ${track.gpu_shares} GPU shares`}
              </span>
              <span className={track.status === "running" ? "chip on" : "chip"}>
                {track.outcome ?? track.status}
              </span>
            </div>
            {track.failure && <p className="err pl-6 wrap-anywhere">{track.failure.message}</p>}
          </li>
        ))}
      </ul>
      {run.decisions.length > 0 && (
        <ol className="grid grid-cols-1 gap-0">
          {run.decisions.map((decision) => (
            <li key={decision.id} className="row">
              <span className="text-[15px] wrap-anywhere">
                {`${[decision.tool, decision.track ?? decision.vm, decision.gpu_shares != null && `to ${decision.gpu_shares}`].filter(Boolean).join(" ")}: ${decision.reason}`}
              </span>
              <span className="label text-ink-3">{when(decision.at)}</span>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

function RunExperiments({ run }: { run: RunDetail }) {
  const title = new Map(run.plan.experiments.map((e) => [e.id, e.title]));
  return (
    <ul data-section="run-experiments" className="grid grid-cols-1 gap-4">
      {run.experiments.length === 0 && <li className="text-ink-3">No experiment has started.</li>}
      {run.experiments.map((experiment) => (
        <li key={experiment.id} className="grid grid-cols-1 gap-0">
          <div className="row">
            <p>
              {experiment.track && (
                <span className="label text-ink-3 mr-3">{experiment.track}</span>
              )}
              <span className="chip mr-3">{experiment.id}</span>
              {title.get(experiment.id)}
            </p>
            <span className="label tabular-nums text-ink-3">
              GPU {seconds(experiment.gpu_seconds)}
            </span>
            <span className={experiment.status === "running" ? "chip on" : "chip"}>
              {experiment.status}
            </span>
          </div>
          {experiment.metrics.map((metric) => (
            <div
              key={metric.id ?? metric.name}
              id={metric.id ? citeAnchor(metric.id) : undefined}
              className="row pl-6"
            >
              <span className="break-all font-mono text-[15px]">{metric.name}</span>
              {typeof metric.baseline === "number" && (
                <span className="label tabular-nums text-ink-3">
                  baseline {num(metric.baseline)}
                </span>
              )}
              <span className="tabular-nums">{num(metric.value)}</span>
            </div>
          ))}
        </li>
      ))}
    </ul>
  );
}

function RunEvents({ runId, live }: { runId: string; live: boolean }) {
  const queryClient = useQueryClient();
  const events = useQuery({
    ...runEventsQuery(queryClient, runId),
    refetchInterval: live ? LIVE_MS : false,
  });
  const { refetch } = events;
  // The last events can land between the final poll and the moment the run settles.
  useEffect(() => {
    if (!live) void refetch();
  }, [live, refetch]);
  const latest = (events.data ?? []).slice(-SHOWN_EVENTS);
  return (
    <section data-section="run-events" className="grid grid-cols-1 gap-3">
      <h3 className="text-xl">Latest events</h3>
      {events.isError && <p className="err">{events.error.message}</p>}
      {latest.length === 0 && !events.isError && <p className="text-ink-3">No event yet.</p>}
      <ol className="grid grid-cols-1 gap-0">
        {latest.map((event) => (
          <li key={event.seq} className="row">
            <span className="text-[15px] wrap-anywhere">{event.message}</span>
            <span className="label text-ink-3">
              {`${event.track ? `${event.track} · ` : ""}${event.source} · ${event.name ?? event.type}`}
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}

function RunFindings({ run, findings }: { run: RunDetail; findings: Findings }) {
  // A report states each result as a metric token, shown as the value the run recorded.
  const known = new Map<string, string>();
  for (const metric of findings.provenance?.metrics ?? []) {
    if (metric.id) known.set(metric.id, num(metric.value));
  }
  const verdicts = findings.hypotheses.map((h) => ({
    hypothesis_id: h.id,
    verdict: h.verdict,
    computed: h.computed,
    evidence: h.evidence,
    agent_note: h.agent_note ?? null,
  }));
  return (
    <FindingsSection
      hypotheses={run.plan.hypotheses}
      verdicts={verdicts}
      report={findings.report_md}
      nextDirections={findings.next_directions}
      known={known}
    />
  );
}

function DraftTest({ run }: { run: RunDetail }) {
  const queryClient = useQueryClient();
  const draft = useMutation({
    mutationFn: () => draftTestRun(run.id),
    onSuccess: (next) => queryClient.setQueryData(leadSessionQuery(run.session_id).queryKey, next),
  });
  return (
    <div data-section="draft-test" className="grid max-w-[72ch] grid-cols-1 gap-2">
      <button
        type="button"
        className="btn"
        disabled={draft.isPending}
        onClick={() => {
          // A new version supersedes the one waiting, the owner's own edit of it included.
          const waiting = queryClient.getQueryData<SessionOut>(
            leadSessionQuery(run.session_id).queryKey,
          )?.plan;
          const sure =
            waiting?.status !== "proposed" ||
            window.confirm(
              `Version ${waiting.version} of the plan is waiting. A new draft replaces it. Go on?`,
            );
          if (sure) draft.mutate();
        }}
      >
        Draft a test run from this run
      </button>
      <p className="label text-ink-3">
        Pass rules are drafted from what this run measured, and the lead checks them. The test plan
        then waits for your approval above.
      </p>
      {draft.error && <p className="err">{draft.error.message}</p>}
    </div>
  );
}
