import { useQueries, useQueryClient, useSuspenseQuery } from "@tanstack/react-query";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import {
  deleteSession,
  leadSessionQuery,
  type RunDetail,
  runEventsQuery,
  runQuery,
  type SessionOut,
  updateSession,
} from "../api/client";
import { count, num } from "../run/format";
import { Conversation } from "../session/conversation";
import { LiveRun } from "../session/live-run";
import { Manage, PollError } from "../session/manage";
import { PlanPanel } from "../session/plan";
import { ErrorPage } from "./-error-page";

export const Route = createFileRoute("/sessions/$id")({
  loader: async ({ context: { queryClient }, params }) => {
    const session = await queryClient.ensureQueryData(leadSessionQuery(params.id));
    // prefetchQuery never throws: a run that cannot be read shows the error in its own panel.
    await Promise.all(
      session.runs.flatMap((run) => [
        queryClient.prefetchQuery(runQuery(run.id)),
        queryClient.prefetchQuery(runEventsQuery(queryClient, run.id)),
      ]),
    );
  },
  component: SessionScreen,
  errorComponent: ({ error }) => (
    <ErrorPage title="This session could not be shown" error={error} />
  ),
});

/** The value each metric token of the session's finished runs stands for, later runs last. */
function recordedMetrics(runs: (RunDetail | undefined)[]): Map<string, string> {
  const known = new Map<string, string>();
  for (const run of runs) {
    for (const metric of run?.findings?.provenance?.metrics ?? []) {
      if (metric.id) known.set(metric.id, num(metric.value));
    }
  }
  return known;
}

function SessionScreen() {
  const { id } = Route.useParams();
  const query = useSuspenseQuery(leadSessionQuery(id));
  const session = query.data;
  const runs = useQueries({ queries: session.runs.map((run) => runQuery(run.id)) });
  return (
    <article className="band">
      <div className="inner grid grid-cols-1 gap-14 pb-24 pt-28">
        <Header session={session} />
        <PollError error={query.isRefetchError ? query.error : null} />
        <Conversation
          session={session}
          known={recordedMetrics(runs.map((run) => run.data))}
          stale={query.isRefetchError}
        />
        {session.plan && <PlanPanel session={session} plan={session.plan} />}
        {session.runs.map((run) => (
          <LiveRun key={run.id} runId={run.id} />
        ))}
      </div>
    </article>
  );
}

function Header({ session }: { session: SessionOut }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const keep = (next: SessionOut) =>
    queryClient.setQueryData(leadSessionQuery(session.id).queryKey, next);
  const toProject = () => navigate({ to: "/projects/$id", params: { id: session.project_id } });
  return (
    <header data-section="header" className="grid grid-cols-1 gap-5">
      <p className="label text-ink-3">
        <Link to="/projects/$id" params={{ id: session.project_id }} className="underline">
          Its project
        </Link>{" "}
        · {session.model} · {count(session.tokens_used)} tokens used
      </p>
      <h1 className="max-w-[28ch] wrap-anywhere text-[clamp(30px,3.6vw,52px)] leading-[1.02] tracking-[-0.04em]">
        {session.title || "Untitled session"}
      </h1>
      {session.archived && (
        <p className="confirm max-w-[72ch]">
          This session is archived. It takes no message and no approval until it is unarchived.
        </p>
      )}
      <Manage
        what="session"
        name={session.title}
        archived={session.archived}
        rename={(title) => updateSession(session.id, { title }).then(keep)}
        setArchived={(archived) => updateSession(session.id, { archived }).then(keep)}
        remove={() => deleteSession(session.id).then(toProject)}
      />
    </header>
  );
}
