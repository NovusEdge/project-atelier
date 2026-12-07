import type { OAuthSession } from "@atproto/oauth-client-browser";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import {
  knownNodes,
  openRun,
  type Preview,
  RefusalError,
  rebuildRun,
  setLicense,
} from "../net/node";
import { sessionQuery } from "../net/oauth";
import { Page, SignInFirst } from "../net/page";
import {
  blobLimit,
  isComplete,
  type Published,
  publish,
  type Step,
  watchWritten,
  writtenRecord,
} from "../net/publish";
import { isChosen, PublishPreview, tooLarge } from "../net/publish-preview";

const STEPS: Record<Step, string> = {
  files: "Fetching the files from the node",
  upload: "Uploading them to your PDS",
  record: "Writing the run record",
  attest: "Asking the node to attest it",
  index: "Asking the registry to index it",
};

export const Route = createFileRoute("/publish/$id")({
  validateSearch: (search: Record<string, unknown>): { node: string } => ({
    node: typeof search.node === "string" ? search.node : "",
  }),
  component: PublishRun,
});

function PublishRun() {
  const { id } = Route.useParams();
  const { node } = Route.useSearch();
  const session = useQuery(sessionQuery);
  if (session.isPending) return null;
  if (!session.data) return <SignInFirst />;
  // The address is a link anyone can craft; only a node the person added is called.
  if (!knownNodes().includes(node)) {
    return (
      <Page title="This node is not in your list">
        <p className="max-w-[60ch] text-ink-2">
          Publishing sends your files to a node's account and asks it to attest them, so the node
          must be one you added.{" "}
          <Link to="/nodes" className="linkish">
            Add it on the nodes page
          </Link>{" "}
          first.
        </p>
      </Page>
    );
  }
  return <Publisher key={id} session={session.data} node={node} id={id} />;
}

/** What to do about a failure, by what the server answered. */
function advice(error: Error): string {
  const status = error instanceof RefusalError ? error.status : null;
  if (status === 409) return "Reload this page to see where the run stands before publishing.";
  if (status === 403) return "The node refuses this, and publishing again will not change that.";
  return "Publishing again picks up where it stopped.";
}

function Outcome({ done }: { done: Published }) {
  const { attestation, indexError } = done;
  return (
    <div className="grid grid-cols-1 gap-2">
      <p className="confirm">
        Published.{" "}
        <Link to="/run/$" params={{ _splat: done.key }} className="linkish">
          See it on the record
        </Link>
      </p>
      {attestation.state === "written" ? (
        <p className="label">The node has attested the record.</p>
      ) : (
        <p className="err">
          The node has not attested the record yet ({attestation.state}).{" "}
          {attestation.error ? `${attestation.error} ` : ""}It keeps trying; publishing again asks
          it once more.
        </p>
      )}
      {indexError && (
        <p className="err">
          The registry has not taken the record yet: {indexError} Publishing again asks it once
          more.
        </p>
      )}
    </div>
  );
}

/**
 * Rebuild, while the node will write the run's folder again and no record names it. A record
 * written but not yet attested has this bundle.json's CID as its key, and a rebuilt bundle.json
 * would leave that record public with nothing to attest it.
 */
function Rebuild({
  preview: p,
  written,
  busy,
  error,
  onRebuild,
}: {
  preview: Preview;
  written: string | null;
  busy: boolean;
  error: Error | null;
  onRebuild: () => void;
}) {
  if (!p.can_rebuild || p.published !== null || written !== null) return null;
  return (
    <div className="grid grid-cols-1 gap-2">
      <button type="button" className="btn light" disabled={busy} onClick={onRebuild}>
        Rebuild from the node's records
      </button>
      {error && <p className="err">{error.message}</p>}
    </div>
  );
}

function Publisher({ session, node, id }: { session: OAuthSession; node: string; id: string }) {
  const queryClient = useQueryClient();
  const previewKey = ["preview", node, id];
  const run = useQuery({ queryKey: previewKey, queryFn: () => openRun(node, id), staleTime: 0 });
  const limit = useQuery({
    queryKey: ["blob-limit", session.did],
    queryFn: () => blobLimit(session),
  });
  const licence = useMutation({
    mutationFn: (license: string) => setLicense(node, id, license),
    onMutate: () => queryClient.cancelQueries({ queryKey: previewKey }),
    onSuccess: (next) => queryClient.setQueryData(previewKey, next),
  });
  const rebuild = useMutation({
    mutationFn: () => rebuildRun(node, id),
    onMutate: () => queryClient.cancelQueries({ queryKey: previewKey }),
    onSuccess: (next) => queryClient.setQueryData(previewKey, next),
  });
  const [step, setStep] = useState<Step | null>(null);
  const [written, setWritten] = useState(() => writtenRecord(node, id));
  useEffect(() => watchWritten(node, id, setWritten), [node, id]);
  const published = useMutation({
    mutationFn: (current: Preview) => publish(session, node, current, setStep),
    onSettled: () => {
      setWritten(writtenRecord(node, id));
      return queryClient.invalidateQueries({ queryKey: previewKey });
    },
  });
  if (run.isPending)
    return (
      <Page title="Publish">
        <p className="label">Reading the run from {node}</p>
      </Page>
    );
  if (run.isError)
    return (
      <Page title="Publish">
        <p className="err">{run.error.message}</p>
      </Page>
    );
  const p = run.data;
  const max = limit.data ?? null;
  const waiting = licence.isPending || limit.isPending || published.isPending || rebuild.isPending;
  const blocked = p.problems.length > 0 || !isChosen(p) || tooLarge(p, max).length > 0 || waiting;
  return (
    <Page title={p.question}>
      <p className="label break-all text-ink-3">From {node}</p>
      {p.problems.length > 0 && (
        <p className="err">This run cannot be published: {p.problems.join("; ")}</p>
      )}
      <PublishPreview
        preview={p}
        limit={max}
        onLicense={(l) => licence.mutate(l)}
        busy={waiting}
        locked={written !== null}
      />
      {licence.isError && <p className="err">{licence.error.message}</p>}
      <Rebuild
        preview={p}
        written={written}
        busy={waiting}
        error={rebuild.error}
        onRebuild={() => rebuild.mutate()}
      />
      {published.data && <Outcome done={published.data} />}
      {(!published.data || !isComplete(published.data)) && (
        <div className="grid grid-cols-1 gap-2">
          <button
            type="button"
            className="btn"
            disabled={blocked}
            onClick={() => published.mutate(p)}
          >
            {p.published ? "Publish again" : "Publish"}
          </button>
          {published.isPending && step && <p className="label">{STEPS[step]}</p>}
          {published.isError && (
            <p className="err">
              {published.error.message}
              {step && ` It stopped while: ${STEPS[step].toLowerCase()}.`} {advice(published.error)}
            </p>
          )}
        </div>
      )}
    </Page>
  );
}
