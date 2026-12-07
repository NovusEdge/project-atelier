import { queryOptions, useSuspenseQuery } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { fetchIndex, NotFound } from "../bundle/load";
import type { RunIndex } from "../bundle/types";
import { when } from "../run/format";
import { ErrorPage } from "./-error-page";

const EMPTY: RunIndex = { schema_version: 1, runs: [] };

const indexQuery = queryOptions({
  queryKey: ["runs"],
  // No index file means nothing is published yet, which is a state of the record and not an error.
  queryFn: () =>
    fetchIndex().catch((error) => {
      if (error instanceof NotFound) return EMPTY;
      throw error;
    }),
});

export const Route = createFileRoute("/")({
  loader: ({ context }) => context.queryClient.ensureQueryData(indexQuery),
  component: Record,
  errorComponent: ({ error }) => <ErrorPage title="The record could not be shown" error={error} />,
});

function Record() {
  const { runs } = useSuspenseQuery(indexQuery).data;
  return (
    <div className="band">
      <div className="inner grid grid-cols-1 gap-10 pb-24 pt-28">
        <header className="grid grid-cols-1 gap-4">
          <h1 className="text-[clamp(36px,5vw,72px)] leading-[0.98] tracking-[-0.04em]">
            The record
          </h1>
          <p className="max-w-[44ch] text-ink-2">
            Every run here can be replayed from its own events, and every number in a report links
            to the job that produced it.
          </p>
        </header>
        {runs.length === 0 ? (
          <p data-section="empty" className="confirm max-w-[72ch]">
            No run has been published yet.
          </p>
        ) : (
          <ul data-section="runs" className="grid grid-cols-1 gap-0">
            {runs.map((run) => (
              <li key={run.key ?? run.id} className="row">
                <div className="grid grid-cols-1 gap-1">
                  <Link to="/run/$" params={{ _splat: run.key ?? run.id }} className="underline">
                    {run.question}
                  </Link>
                  <p className="label text-ink-3">
                    {when(run.created_at)} · {run.kind} · {run.origin} · {run.experiments}{" "}
                    {run.experiments === 1 ? "experiment" : "experiments"}
                    {run.has_video ? " · video" : ""}
                  </p>
                </div>
                <p className="label tabular-nums text-ink-3">
                  {run.verdicts.supported} supported · {run.verdicts.refuted} refuted ·{" "}
                  {run.verdicts.inconclusive} inconclusive
                </p>
                <span className={run.status === "failed" ? "chip on" : "chip"}>{run.status}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
