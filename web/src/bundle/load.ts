import type { Bundle, RunEvent, RunIndex, RunStatus } from "./types";

/** Where bundles are served from. The dev server serves fixtures/runs here, or the runs/ of the folder ATELIER_RUNS_DIR names (vite.config.ts). */
export const RUNS_BASE = "/runs";

/**
 * A run's key: the bundle id for a run in a folder (the pattern of `id` in
 * bundle/schema/bundle.v1.schema.json), or "<did>/<rkey>" for a run the registry mirrors.
 */
export const RUN_KEY =
  /^(?:[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]{1,80}|did:[a-z]+:[A-Za-z0-9._:%-]{1,2000}\/(?!\.{1,2}$)[A-Za-z0-9._:~-]{1,512})$/;

export function isPublished(key: string): boolean {
  return key.startsWith("did:");
}

const SUPPORTED: readonly unknown[] = [1];

export class UnsupportedVersion extends Error {
  constructor(found: unknown) {
    super(`This record uses format version ${String(found)}, which this app cannot read.`);
    this.name = "UnsupportedVersion";
  }
}

export class NotFound extends Error {
  constructor(what: string) {
    super(`${what} was not found.`);
    this.name = "NotFound";
  }
}

function versioned<T>(data: unknown): T {
  const version = (data as { schema_version?: unknown } | null)?.schema_version;
  if (!SUPPORTED.includes(version)) throw new UnsupportedVersion(version);
  return data as T;
}

export function parseBundle(text: string): Bundle {
  return versioned<Bundle>(JSON.parse(text));
}

export function parseIndex(text: string): RunIndex {
  return versioned<RunIndex>(JSON.parse(text));
}

export function parseEvents(text: string): RunEvent[] {
  const events: RunEvent[] = [];
  for (const line of text.split("\n")) {
    if (line.trim() !== "") events.push(versioned<RunEvent>(JSON.parse(line)));
  }
  return events;
}

/** A link from a bundle is followed only when it is http or https. */
export function safeUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

/** The same pattern as `media.path` in bundle/schema/bundle.v1.schema.json. */
const MEDIA_PATH = /^media\/[A-Za-z0-9._-]+\.(mp4|webm|png|jpg|jpeg|gif|json|csv|txt)$/;

/** The address of a bundle's media file, or null when the path is not a plain file under media/. */
export function mediaUrl(key: string, path: string): string | null {
  if (!RUN_KEY.test(key) || !MEDIA_PATH.test(path)) return null;
  return `${RUNS_BASE}/${key}/${path}`;
}

async function text(url: string, what: string): Promise<string> {
  const response = await fetch(url);
  // A static host answers a missing file with its index.html, so a 200 that is HTML is also a miss.
  const html = response.headers.get("content-type")?.includes("text/html") ?? false;
  if (response.status === 404 || html) throw new NotFound(what);
  if (!response.ok) throw new Error(`${what} could not be loaded (HTTP ${response.status}).`);
  return response.text();
}

export async function fetchIndex(): Promise<RunIndex> {
  return parseIndex(await text(`${RUNS_BASE}/index.json`, "The list of runs"));
}

export async function fetchRun(key: string): Promise<{ bundle: Bundle; events: RunEvent[] }> {
  if (!RUN_KEY.test(key)) throw new NotFound("This run");
  const [bundle, events] = await Promise.all([
    text(`${RUNS_BASE}/${key}/bundle.json`, "This run"),
    text(`${RUNS_BASE}/${key}/events.jsonl`, "This run's events"),
  ]);
  return { bundle: parseBundle(bundle), events: parseEvents(events) };
}

/** How often a run page asks the registry again, or false to stop. A queued run is about to be
 * checked, so it is asked about quickly; an attestation can take up to a day. */
export function statusPollMs(status: RunStatus | null | undefined): number | false {
  if (!status) return false;
  if (status.state === "queued") return 5000;
  return status.attestation === "awaiting" ? 60_000 : false;
}

/** What the registry knows about a published run, or null for a run read from a folder. */
export async function fetchStatus(key: string): Promise<RunStatus | null> {
  if (!RUN_KEY.test(key) || !isPublished(key)) return null;
  return JSON.parse(await text(`/api/runs/${key}`, "This run")) as RunStatus;
}
