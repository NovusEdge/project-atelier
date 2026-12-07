import { useQuery } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { knownNodes, type NodeRun, nodeRuns } from "../net/node";
import { sessionQuery } from "../net/oauth";
import { Page, SignInFirst } from "../net/page";

export const Route = createFileRoute("/publish/")({ component: PublishIndex });

function state(run: NodeRun): string {
  if (run.published) return "published";
  if (run.problems.length > 0) return "cannot be published";
  return `${run.kind} run`;
}

function NodeRuns({ node }: { node: string }) {
  const runs = useQuery({
    queryKey: ["node-runs", node],
    queryFn: () => nodeRuns(node),
    staleTime: 0,
  });
  return (
    <section className="grid grid-cols-1 gap-2">
      <h2 className="break-all text-3xl">{node}</h2>
      {runs.isPending && <p className="label">Asking the node for its runs</p>}
      {runs.isError && <p className="err">{runs.error.message}</p>}
      <ul className="grid grid-cols-1 gap-0">
        {(runs.data ?? []).map((run) => (
          <li key={run.id} className="row">
            <Link to="/publish/$id" params={{ id: run.id }} search={{ node }} className="underline">
              {run.question}
            </Link>
            <span className="label text-ink-3">{state(run)}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function PublishIndex() {
  const session = useQuery(sessionQuery);
  if (session.isPending) return null;
  if (!session.data) return <SignInFirst />;
  const nodes = knownNodes();
  return (
    <Page title="Publish a run">
      {nodes.length === 0 ? (
        <p className="confirm max-w-[72ch]">
          No node yet.{" "}
          <Link to="/nodes" className="linkish">
            Add one
          </Link>{" "}
          to publish its runs.
        </p>
      ) : (
        <>
          {nodes.map((node) => (
            <NodeRuns key={node} node={node} />
          ))}
          <p>
            <Link to="/nodes" className="linkish">
              Manage nodes
            </Link>
          </p>
        </>
      )}
    </Page>
  );
}
