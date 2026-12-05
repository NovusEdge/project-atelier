import type { Bundle, RunEvent, RunIndex } from "./types";

/** Where bundles are served from. The dev server serves fixtures/runs here, or the runs/ of the folder ATELIER_RUNS_DIR names (vite.config.ts). */
export const RUNS_BASE = "/runs";

/** The same pattern as `id` in bundle/schema/bundle.v1.schema.json. */
export const RUN_ID = /^[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]{1,80}$/;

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
export function mediaUrl(runId: string, path: string): string | null {
  if (!RUN_ID.test(runId) || !MEDIA_PATH.test(path)) return null;
  return `${RUNS_BASE}/${runId}/${path}`;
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

export async function fetchRun(id: string): Promise<{ bundle: Bundle; events: RunEvent[] }> {
  if (!RUN_ID.test(id)) throw new NotFound("This run");
  const [bundle, events] = await Promise.all([
    text(`${RUNS_BASE}/${id}/bundle.json`, "This run"),
    text(`${RUNS_BASE}/${id}/events.jsonl`, "This run's events"),
  ]);
  return { bundle: parseBundle(bundle), events: parseEvents(events) };
}
