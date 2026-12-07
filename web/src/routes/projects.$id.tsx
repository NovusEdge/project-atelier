import { useMutation, useQueryClient, useSuspenseQuery } from "@tanstack/react-query";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import type { FormEvent } from "react";
import {
  createSession,
  modelsQuery,
  projectQuery,
  type RunSummary,
  type SessionSummary,
  say,
} from "../api/client";
import { Page } from "../net/page";
import { when } from "../run/format";
import { SourcesSection } from "../run/plan";
import { PollError } from "../session/manage";
import { isLive } from "../session/state";
import { ErrorPage } from "./-error-page";

export const Route = createFileRoute("/projects/$id")({
  loader: ({ context, params }) =>
    Promise.all([
      context.queryClient.ensureQueryData(projectQuery(params.id)),
      context.queryClient.ensureQueryData(modelsQuery),
    ]),
  component: ProjectScreen,
  errorComponent: ({ error }) => (
    <ErrorPage title="This project could not be shown" error={error} />
  ),
});

function ProjectScreen() {
  const { id } = Route.useParams();
  const query = useSuspenseQuery(projectQuery(id));
  const project = query.data;
  return (
    <Page title={project.name}>
      <PollError error={query.isRefetchError ? query.error : null} />
      {project.archived ? (
        <p className="confirm max-w-[72ch]">
          This project is archived. It keeps its sessions and runs, and takes no new session until
          it is unarchived on the projects page.
        </p>
      ) : (
        <NewSession projectId={project.id} />
      )}
      <Sessions sessions={project.sessions} />
      <Runs runs={project.runs} />
      <SourcesSection
        sources={project.sources}
        empty="Nothing is on the reading list yet. A session's lead adds each source it reads."
      />
    </Page>
  );
}

/** The model picker: the API fixes a session's model when the session is created. */
function NewSession({ projectId }: { projectId: string }) {
  const models = useSuspenseQuery(modelsQuery).data;
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const start = useMutation({
    mutationFn: async ({ model, question }: { model: string; question: string }) => {
      const session = await createSession(projectId, model);
      await say(session.id, question);
      return session;
    },
    onSuccess: (session) => navigate({ to: "/sessions/$id", params: { id: session.id } }),
    // A session that was created before its question failed still shows in the list.
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["project", projectId] }),
  });
  if (models.length === 0) {
    return (
      <p data-section="new-session" className="err">
        No model is offered, so no session can start: the node's API has no provider key for any
        model in LEAD_MODELS.
      </p>
    );
  }
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const question = String(form.get("question") ?? "").trim();
    if (question) start.mutate({ model: String(form.get("model")), question });
  };
  return (
    <form
      data-section="new-session"
      onSubmit={submit}
      className="grid max-w-[72ch] grid-cols-1 gap-3"
    >
      <h2 className="text-3xl">New session</h2>
      <fieldset className="grid grid-cols-1 gap-2">
        <legend className="label mb-2 text-ink-3">The lead's model</legend>
        <div className="choices">
          {models.map((model, i) => (
            <label key={model.id} className="choice">
              <input type="radio" name="model" value={model.id} defaultChecked={i === 0} />
              <span>
                {model.name} · {model.provider}
              </span>
            </label>
          ))}
        </div>
      </fieldset>
      <textarea
        className="input"
        name="question"
        aria-label="Your question"
        placeholder="Ask the lead a research question"
        rows={4}
        maxLength={8000}
        required
      />
      <button type="submit" className="btn" disabled={start.isPending}>
        Start the session
      </button>
      {start.error && <p className="err">{start.error.message}</p>}
    </form>
  );
}

function Sessions({ sessions }: { sessions: SessionSummary[] }) {
  return (
    <section data-section="sessions" className="grid grid-cols-1 gap-4">
      <h2 className="text-3xl">Sessions</h2>
      {sessions.length === 0 && <p className="text-ink-3">No session yet.</p>}
      <ul className="grid grid-cols-1 gap-0">
        {sessions.map((session) => (
          <li key={session.id} className="row">
            <Link
              to="/sessions/$id"
              params={{ id: session.id }}
              className="underline wrap-anywhere"
            >
              {session.title || "Untitled session"}
            </Link>
            <span className="label text-ink-3">
              {session.model} · {when(session.created_at)}
            </span>
            {session.working && (
              <span className="label">
                <span className="dot" />
                the lead is working
              </span>
            )}
            {session.archived && <span className="chip">archived</span>}
          </li>
        ))}
      </ul>
    </section>
  );
}

function Runs({ runs }: { runs: RunSummary[] }) {
  return (
    <section data-section="runs" className="grid grid-cols-1 gap-4">
      <h2 className="text-3xl">Runs</h2>
      {runs.length === 0 && (
        <p className="text-ink-3">No run yet. A run starts when you approve a plan.</p>
      )}
      <ul className="grid grid-cols-1 gap-0">
        {runs.map((run) => (
          <li key={run.id} className="row">
            <Link
              to="/sessions/$id"
              params={{ id: run.session_id }}
              hash={`run-${run.id}`}
              className="underline wrap-anywhere"
            >
              {run.question}
            </Link>
            <span className="label text-ink-3">
              {run.kind} run · {when(run.started_at)}
            </span>
            <span className={isLive(run) ? "chip on" : "chip"}>{run.status}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
