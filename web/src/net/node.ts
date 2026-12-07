const KEY = "atelier.nodes";

/** The nodes this browser knows, by origin. The list never leaves the browser. */
export function knownNodes(): string[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    // Before the schema version, the list was stored bare.
    const list = Array.isArray(stored) ? stored : (stored as { nodes?: unknown } | null)?.nodes;
    return Array.isArray(list) ? list.filter((n): n is string => typeof n === "string") : [];
  } catch {
    return [];
  }
}

function save(nodes: string[]): string[] {
  localStorage.setItem(KEY, JSON.stringify({ schema_version: 1, nodes }));
  return nodes;
}

export function addNode(origin: string): string[] {
  return save([...new Set([...knownNodes(), origin])]);
}

export function removeNode(origin: string): string[] {
  return save(knownNodes().filter((n) => n !== origin));
}

/** The origin of a node's address, or null for one the app will not call. Plain http is allowed
 * only for this machine in development. */
export function nodeOrigin(input: string, dev: boolean): string | null {
  try {
    const url = new URL(input.trim());
    if (url.protocol === "https:") return url.origin;
    const local = url.hostname === "127.0.0.1" || url.hostname === "localhost";
    return dev && local && url.protocol === "http:" ? url.origin : null;
  } catch {
    return null;
  }
}

/** The node's publish endpoints (api/app/net/node.py). */
export type StrongRef = { uri: string; cid: string };
export type NodeRun = {
  id: string;
  question: string;
  kind: "explore" | "test";
  origin: string;
  status: string;
  license: string | null;
  published: StrongRef | null;
  problems: string[];
};
export type NodeFile = { path: string; bytes: number; mime_type: string };
export type Preview = NodeRun & {
  node: string | null;
  created_at: string | null;
  fork_of: StrongRef | null;
  reproduces: StrongRef | null;
  files: NodeFile[];
  total_bytes: number;
  /** What the node did not put in the bundle, each with why. */
  left_out: string[];
  /** Whether the node will write the run's folder again: it wrote it, and it is not published. */
  can_rebuild: boolean;
};
export type Attestation = {
  state: "none" | "draft" | "queued" | "written";
  uri: string | null;
  error: string | null;
};

/** A refusal from the node or the registry, with the HTTP status the page picks its advice by. */
export class RefusalError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

type Invalid = { loc?: (string | number)[]; msg?: string };

/** FastAPI refuses a request that fails validation with a list of problems, each at a location
 * whose first part says where in the request it is ("body", "query"). */
function detailText(detail: unknown): string | null {
  if (typeof detail === "string") return detail || null;
  if (!Array.isArray(detail) || detail.length === 0) return null;
  return detail
    .map(({ loc, msg }: Invalid) => {
      const where = (loc ?? []).slice(1).join(".");
      return where ? `${where}: ${msg}` : String(msg);
    })
    .join("; ");
}

/** The reason a server gave for a refusal, as it gave it and ended with a full stop, or
 * `fallback` when it gave none. */
export async function refusal(response: Response, fallback: string): Promise<RefusalError> {
  const detail = await response.json().then(
    (body) => body?.detail,
    () => null,
  );
  const text = detailText(detail) ?? fallback;
  return new RefusalError(/[.!?]$/.test(text) ? text : `${text}.`, response.status);
}

const segments = (path: string) => path.split("/").map(encodeURIComponent).join("/");

async function call<T>(node: string, path: string, init?: RequestInit): Promise<T> {
  // The node asks for its owner login; `include` sends the one the browser holds for it.
  const response = await fetch(`${node}/api/node${path}`, { ...init, credentials: "include" });
  if (!response.ok) throw await refusal(response, `The node answered HTTP ${response.status}.`);
  return (await response.json()) as T;
}

const JSON_BODY = { "content-type": "application/json" };
const run = (id: string) => `/runs/${segments(id)}`;

export const nodeRuns = (node: string) => call<NodeRun[]>(node, "/runs");
/** The run's preview. The node writes a finished run's folder the first time it is opened, and
 * never again here, so a refetch leaves a chosen licence in place. */
export const openRun = (node: string, id: string) =>
  call<Preview>(node, `${run(id)}/open`, { method: "POST" });
export const rebuildRun = (node: string, id: string) =>
  call<Preview>(node, `${run(id)}/rebuild`, { method: "POST" });
export const setLicense = (node: string, id: string, license: string) =>
  call<Preview>(node, `${run(id)}/license`, {
    method: "PUT",
    headers: JSON_BODY,
    body: JSON.stringify({ license }),
  });
export const requestAttestation = (node: string, id: string, ref: StrongRef) =>
  call<Attestation>(node, `${run(id)}/attest`, {
    method: "POST",
    headers: JSON_BODY,
    body: JSON.stringify(ref),
  });

/** Whether the node attests runs for this account. Asked before a record is written, because a
 * record the node will not attest stays public. */
export const publisherAllowed = async (node: string, did: string) =>
  (await call<{ allowed: boolean }>(node, `/publishers/${encodeURIComponent(did)}`)).allowed;

export async function nodeFile(node: string, id: string, path: string): Promise<Uint8Array> {
  const response = await fetch(`${node}/api/node${run(id)}/files/${segments(path)}`, {
    credentials: "include",
  });
  if (!response.ok) {
    throw await refusal(
      response,
      `${path} could not be fetched from the node (HTTP ${response.status}).`,
    );
  }
  return new Uint8Array(await response.arrayBuffer());
}
