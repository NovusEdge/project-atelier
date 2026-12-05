import { queryOptions, useSuspenseQuery } from "@tanstack/react-query";
import { createFileRoute, notFound } from "@tanstack/react-router";
import { useMemo } from "react";
import { fetchRun, NotFound } from "../bundle/load";
import { timeline, viewAt } from "../bundle/timeline";
import { RunPage } from "../run/run-page";
import { useReplay } from "../run/use-replay";
import { ErrorPage } from "./-error-page";

const runQuery = (id: string) =>
  queryOptions({ queryKey: ["run", id], queryFn: () => fetchRun(id) });

export const Route = createFileRoute("/run/$id")({
  loader: async ({ context, params }) => {
    try {
      await context.queryClient.ensureQueryData(runQuery(params.id));
    } catch (error) {
      if (error instanceof NotFound) throw notFound();
      throw error;
    }
  },
  // The key gives each run its own replay clock when the address changes from one run to another.
  component: () => {
    const { id } = Route.useParams();
    return <Run key={id} id={id} />;
  },
  errorComponent: ({ error }) => <ErrorPage title="This run could not be shown" error={error} />,
});

function Run({ id }: { id: string }) {
  const { bundle, events } = useSuspenseQuery(runQuery(id)).data;
  const tl = useMemo(() => timeline(bundle, events), [bundle, events]);
  const replay = useReplay(tl);
  const view = useMemo(() => viewAt(bundle, events, tl, replay.t), [bundle, events, tl, replay.t]);
  return <RunPage bundle={bundle} tl={tl} view={view} replay={replay} />;
}
