import { Client, l } from "@atproto/lex";
import type { OAuthSession } from "@atproto/oauth-client-browser";
import * as run from "../lexicons/dev/khimani/atelier/run";
import { blobCid } from "./cid";
import {
  type Attestation,
  nodeFile,
  type Preview,
  publisherAllowed,
  refusal,
  requestAttestation,
} from "./node";
import { isChosen } from "./publish-preview";

export type Step = "files" | "upload" | "record" | "attest" | "index";

/** The largest blob the person's PDS takes, or null when it does not say. */
export async function blobLimit(session: OAuthSession): Promise<number | null> {
  const { aud } = await session.getTokenInfo();
  const response = await fetch(new URL("/xrpc/com.atproto.server.describeServer", aud).href);
  if (!response.ok) return null;
  const limit: unknown = (await response.json()).blobUploadLimit;
  return typeof limit === "number" ? limit : null;
}

const writtenKey = (node: string, id: string) => `atelier.written.${node}/${id}`;

/** The URI of the record an earlier publish of this run wrote, until the node has attested it.
 * The licence is part of bundle.json and so of the record's key: changing it in between would
 * write a second record and leave this one public without an attestation. */
export function writtenRecord(node: string, id: string): string | null {
  try {
    const stored = localStorage.getItem(writtenKey(node, id));
    if (stored === null) return null;
    // Before the schema version, the value was the bare address.
    if (stored.startsWith("at://")) return stored;
    const parsed: unknown = JSON.parse(stored);
    const uri = (parsed as { uri?: unknown } | null)?.uri;
    return typeof uri === "string" ? uri : null;
  } catch {
    return null;
  }
}

/** Calls `onChange` with the run's written record when another tab changes it. Returns the unsubscribe. */
export function watchWritten(
  node: string,
  id: string,
  onChange: (uri: string | null) => void,
): () => void {
  const listener = (event: StorageEvent) => {
    if (event.key === null || event.key === writtenKey(node, id)) onChange(writtenRecord(node, id));
  };
  window.addEventListener("storage", listener);
  return () => window.removeEventListener("storage", listener);
}

function remember(node: string, id: string, uri: string | null) {
  try {
    if (uri === null) localStorage.removeItem(writtenKey(node, id));
    else localStorage.setItem(writtenKey(node, id), JSON.stringify({ schema_version: 1, uri }));
  } catch {
    // Without storage the licence is not held fixed; the node still refuses a changed licence once published.
  }
}

/** The node's fields as the lexicon types them, or an error naming the field. These are checked
 * before any upload; the full record is validated again when it is written. */
function nodeFields(p: Preview): { node: l.DidString; createdAt: l.DatetimeString } {
  if (!l.isDidString(p.node)) throw new Error(`The node's own account, "${p.node}", is not a DID.`);
  if (!l.isDatetimeString(p.created_at)) {
    throw new Error(`The run's creation time, "${p.created_at}", is not a datetime.`);
  }
  return { node: p.node, createdAt: p.created_at };
}

function record(p: Preview, fields: ReturnType<typeof nodeFields>, files: run.File[]) {
  return {
    schemaVersion: 1 as const,
    kind: p.kind,
    license: p.license as string,
    ...fields,
    files,
    ...(p.fork_of ? { forkOf: p.fork_of as NonNullable<run.Main["forkOf"]> } : {}),
    ...(p.reproduces ? { reproduces: p.reproduces as NonNullable<run.Main["reproduces"]> } : {}),
  };
}

async function fetchFiles(node: string, p: Preview) {
  const files = await Promise.all(
    p.files.map(async (f) => ({ ...f, data: await nodeFile(node, p.id, f.path) })),
  );
  for (const f of files) {
    if (f.data.length !== f.bytes) {
      throw new Error(`${f.path} is ${f.data.length} bytes, not the ${f.bytes} the node declared.`);
    }
  }
  return files;
}

async function indexRecord(ref: { uri: string; cid: string }): Promise<string | null> {
  const response = await fetch("/api/index", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(ref),
  });
  if (response.ok) return null;
  return (await refusal(response, `The registry answered HTTP ${response.status}.`)).message;
}

export type Published = {
  uri: string;
  cid: string;
  key: string;
  attestation: Attestation;
  /** Why the registry did not take the record, or null once it did. */
  indexError: string | null;
};

/**
 * Publishes a run. The files go to the person's PDS as blobs and the record is written last, so a
 * PDS drops the blobs of a publish that stops early. Then the node attests the record and the
 * registry is asked to index it. The record's key and content are fixed by the node's files and
 * preview, so running this again rewrites the same record.
 */
export async function publish(
  session: OAuthSession,
  node: string,
  p: Preview,
  onStep: (step: Step) => void,
): Promise<Published> {
  if (!isChosen(p)) throw new Error("Choose a licence first.");
  const fields = nodeFields(p);
  if (!(await publisherAllowed(node, session.did))) {
    throw new Error("This node does not attest runs for your account yet.");
  }
  onStep("files");
  const files = await fetchFiles(node, p);
  const bundle = files.find((f) => f.path === "bundle.json");
  if (!bundle) throw new Error("The node sent no bundle.json.");
  const client = new Client(session);
  onStep("upload");
  const refs: run.File[] = [];
  for (const f of files) {
    const uploaded = await client.uploadBlob(f.data, {
      encoding: f.mime_type as `${string}/${string}`,
    });
    refs.push({ path: f.path, blob: uploaded.body.blob, bytes: f.data.length });
  }
  onStep("record");
  const rkey = await blobCid(bundle.data);
  const put = await client.put(run.main, record(p, fields, refs), {
    rkey,
    validateRequest: true,
  });
  const written = { uri: put.uri, cid: put.cid };
  remember(node, p.id, written.uri);
  onStep("attest");
  let attestation: Attestation;
  try {
    attestation = await requestAttestation(node, p.id, written);
  } catch (error) {
    // The record is already public. The registry can show it as awaiting an attestation, and
    // looks for one for a day, but only once it knows the record exists.
    await indexRecord(written).catch(() => null);
    throw error;
  }
  if (attestation.state === "written") remember(node, p.id, null);
  onStep("index");
  const indexError = await indexRecord(written);
  return { ...written, key: `${session.did}/${rkey}`, attestation, indexError };
}

/** Whether the node has attested the record and the registry has taken it, so there is nothing
 * left to ask again. */
export const isComplete = (done: Published) =>
  done.attestation.state === "written" && done.indexError === null;
