import { queryOptions, useSuspenseQuery } from "@tanstack/react-query";
import { createFileRoute, notFound } from "@tanstack/react-router";
import { useMemo } from "react";
import { fetchRun, fetchStatus, NotFound, statusPollMs } from "../bundle/load";
import { timeline, viewAt } from "../bundle/timeline";
import type { RunStatus } from "../bundle/types";
import { RunStatusPage } from "../run/network";
import { RunPage } from "../run/run-page";
import { useReplay } from "../run/use-replay";
import { ErrorPage } from "./-error-page";

// While the registry is still checking a run or waiting for its attestation, the page asks again.
const statusQuery = (key: string) =>
  queryOptions({
    queryKey: ["status", key],
    queryFn: () => fetchStatus(key),
    staleTime: 0,
    refetchInterval: (query) => statusPollMs(query.state.data),
  });

const runQuery = (key: string) =>
  queryOptions({ queryKey: ["run", key], queryFn: () => fetchRun(key) });

/** A run read from a folder has no status. A published run has files once it is accepted. */
function hasFiles(status: RunStatus | null): boolean {
  return status === null || status.state === "accepted" || status.state === "withdrawn";
}

export const Route = createFileRoute("/run/$")({
  loader: async ({ context, params }) => {
    const key = params._splat ?? "";
    try {
      const status = await context.queryClient.ensureQueryData(statusQuery(key));
      if (hasFiles(status)) await context.queryClient.ensureQueryData(runQuery(key));
    } catch (error) {
      if (error instanceof NotFound) throw notFound();
      throw error;
    }
  },
  // The key gives each run its own replay clock when the address changes from one run to another.
  component: () => {
    const key = Route.useParams()._splat ?? "";
    return <RunRoute key={key} runKey={key} />;
  },
  errorComponent: ({ error }) => <ErrorPage title="This run could not be shown" error={error} />,
});

function RunRoute({ runKey }: { runKey: string }) {
  const status = useSuspenseQuery(statusQuery(runKey)).data;
  if (status && !hasFiles(status)) return <RunStatusPage status={status} />;
  return <Run runKey={runKey} status={status} />;
}

function Run({ runKey, status }: { runKey: string; status: RunStatus | null }) {
  const { bundle, events } = useSuspenseQuery(runQuery(runKey)).data;
  const tl = useMemo(() => timeline(bundle, events), [bundle, events]);
  const replay = useReplay(tl);
  const view = useMemo(() => viewAt(bundle, events, tl, replay.t), [bundle, events, tl, replay.t]);
  return (
    <RunPage runKey={runKey} bundle={bundle} tl={tl} view={view} replay={replay} network={status} />
  );
}
