import { Link } from "@tanstack/react-router";
import type { RunStatus } from "../bundle/types";

const ATTESTATION = {
  attested: "Attested by the node that ran it",
  awaiting: "Awaiting attestation from the node that ran it",
  unattested: "Unattested: no trusted node has attested this run",
} as const;

function RunLink({ runKey }: { runKey: string }) {
  return (
    <Link to="/run/$" params={{ _splat: runKey }} className="underline break-all">
      {runKey}
    </Link>
  );
}

function Lineage({ title, keys }: { title: string; keys: string[] }) {
  if (keys.length === 0) return null;
  return (
    <div className="grid grid-cols-1 gap-1">
      <p className="label">{title}</p>
      <ul className="grid grid-cols-1 gap-1">
        {keys.map((key) => (
          <li key={key}>
            <RunLink runKey={key} />
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Who published a run, whether its node attested it, and the runs it came from or led to. */
export function NetworkSection({ status }: { status: RunStatus }) {
  return (
    <section data-section="network" className="grid grid-cols-1 gap-2">
      {status.state === "withdrawn" && (
        <p className="confirm max-w-[72ch]">
          Withdrawn by its publisher. This page keeps what a reproduction needs: the question, the
          plan and its pass rules, the commands and code, the sources, the metrics and the verdicts.
        </p>
      )}
      {status.attestation && <p className="label">{ATTESTATION[status.attestation]}</p>}
      <p className="label break-all text-ink-3">
        {status.publisher
          ? `Published by ${status.publisher}`
          : "Published by an account that no longer exists"}
        {status.node ? ` · ran on ${status.node}` : ""}
        {status.license ? ` · ${status.license}` : ""}
      </p>
      {status.fork_of && (
        <p className="label">
          Forked from <RunLink runKey={status.fork_of} />
        </p>
      )}
      {status.reproduces && (
        <p className="label">
          Reproduces <RunLink runKey={status.reproduces} />
        </p>
      )}
      <Lineage title="Forks" keys={status.forks} />
      <Lineage title="Reproductions" keys={status.reproductions} />
    </section>
  );
}

/** A published run with no files to show yet: still being checked, or refused with its reason. */
export function RunStatusPage({ status }: { status: RunStatus }) {
  const refused = status.state === "refused";
  return (
    <div className="band">
      <div className="inner grid grid-cols-1 gap-4 pt-28">
        <h1 className="text-4xl">
          {refused ? "This run was refused" : "This run is being checked"}
        </h1>
        {refused ? (
          <p data-section="refusal" className="err max-w-[72ch] break-words">
            {status.reason}
          </p>
        ) : (
          <p className="text-ink-2">
            The registry is fetching its files and running the gate. This page updates when it is
            done.
          </p>
        )}
      </div>
    </div>
  );
}
