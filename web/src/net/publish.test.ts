import type { OAuthSession } from "@atproto/oauth-client-browser";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FILES, PREVIEW } from "../testing/net";
import { blobCid } from "./cid";
import { blobLimit, isComplete, publish, type Step, watchWritten, writtenRecord } from "./publish";

const NODE = "https://node.example";
const enc = new TextEncoder();
type Call = { path: string; body: unknown };

/** A signed-in session whose PDS takes every upload and record it is sent. */
function fakeSession(calls: Call[]): OAuthSession {
  return {
    did: "did:plc:alice",
    getTokenInfo: async () => ({ aud: "https://pds.example" }),
    async fetchHandler(path: string, init?: RequestInit): Promise<Response> {
      if (path.startsWith("/xrpc/com.atproto.repo.uploadBlob")) {
        const data = new Uint8Array(await new Response(init?.body as BodyInit).arrayBuffer());
        const mimeType = new Headers(init?.headers).get("content-type");
        calls.push({ path, body: data.length });
        const ref = { $link: await blobCid(data) };
        return Response.json({ blob: { $type: "blob", ref, mimeType, size: data.length } });
      }
      const body = JSON.parse(await new Response(init?.body as BodyInit).text());
      calls.push({ path, body });
      const uri = `at://did:plc:alice/${body.collection}/${body.rkey}`;
      return Response.json({
        uri,
        cid: "bafyreidkjtvnkamj2t3fyt5j7jbvsufjmh5vc4ljsiyxyo75yfay27vhja",
      });
    },
  } as unknown as OAuthSession;
}

type Answers = {
  allowed?: boolean;
  attest?: () => Response;
  index?: () => Response;
  files?: Record<string, string>;
};

const ACCEPTED = () => Response.json({ state: "accepted" }, { status: 202 });
const DESCRIBE_SERVER = () =>
  Response.json({
    did: "did:web:pds.example",
    availableUserDomains: [],
    blobUploadLimit: 5_000_000,
  });
const WRITTEN = () =>
  Response.json({ state: "written", uri: "at://did:plc:node/x/y", error: null });

/** The node's files, publishers and attestation, the registry's index and the PDS's limit, behind
 * fetch. Returns the POSTs and the URLs fetched. */
function serveNodeAndRegistry(answers: Answers = {}): { posted: string[]; fetched: string[] } {
  const { allowed = true, attest = WRITTEN, index = ACCEPTED, files = FILES } = answers;
  const seen = { posted: [] as string[], fetched: [] as string[] };
  const routes: [(url: string) => boolean, () => Response][] = [
    [(url) => url.includes("/api/node/publishers/"), () => Response.json({ allowed })],
    [(url) => url.endsWith("/attest"), attest],
    [(url) => url.endsWith("/api/index"), index],
    [(url) => url.endsWith("describeServer"), DESCRIBE_SERVER],
  ];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    seen.fetched.push(url);
    if (init?.method === "POST") seen.posted.push(url);
    const file = url.match(/\/files\/(.+)$/);
    if (file) return new Response(enc.encode(files[file[1]]));
    const route = routes.find(([matches]) => matches(url));
    if (!route) throw new Error(`unexpected fetch ${url}`);
    return route[1]();
  });
  return seen;
}

let store: Map<string, string>;

beforeEach(() => {
  store = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => store.set(key, value),
    removeItem: (key: string) => store.delete(key),
  });
});

afterEach(() => vi.unstubAllGlobals());

describe("publish", () => {
  it("uploads every file, writes the record under the CID of bundle.json, then asks for attestation and indexing", async () => {
    const calls: Call[] = [];
    const { posted } = serveNodeAndRegistry();
    const steps: Step[] = [];
    const out = await publish(fakeSession(calls), NODE, PREVIEW, (step) => steps.push(step));
    const rkey = await blobCid(enc.encode(FILES["bundle.json"]));
    expect(steps).toEqual(["files", "upload", "record", "attest", "index"]);
    expect(calls.map((c) => c.path)).toEqual([
      "/xrpc/com.atproto.repo.uploadBlob",
      "/xrpc/com.atproto.repo.uploadBlob",
      "/xrpc/com.atproto.repo.putRecord",
    ]);
    const put = calls[2].body as {
      rkey: string;
      record: { createdAt: string; license: string; files: { blob: { ref: { $link: string } } }[] };
    };
    expect(put.rkey).toBe(rkey);
    expect(put.record.createdAt).toBe(PREVIEW.created_at);
    expect(put.record.license).toBe("CC-BY-4.0");
    expect(put.record.files.map((f) => f.blob.ref.$link)).toEqual([
      rkey,
      await blobCid(enc.encode(FILES["events.jsonl"])),
    ]);
    expect(posted).toEqual([`${NODE}/api/node/runs/${PREVIEW.id}/attest`, "/api/index"]);
    expect(out.key).toBe(`did:plc:alice/${rkey}`);
    expect(out.attestation.state).toBe("written");
    expect(out.indexError).toBeNull();
  });

  it("writes the same record when it runs again", async () => {
    const first: Call[] = [];
    const second: Call[] = [];
    serveNodeAndRegistry();
    await publish(fakeSession(first), NODE, PREVIEW, () => {});
    await publish(fakeSession(second), NODE, PREVIEW, () => {});
    expect(second[2].body).toEqual(first[2].body);
  });

  it("keeps the written record on file after a failed attestation request, and clears it on the retry that succeeds", async () => {
    const first: Call[] = [];
    const second: Call[] = [];
    let refuse = true;
    serveNodeAndRegistry({
      attest: () => {
        if (!refuse) return WRITTEN();
        refuse = false;
        return Response.json({ detail: "the node's PDS is down" }, { status: 502 });
      },
    });
    await expect(publish(fakeSession(first), NODE, PREVIEW, () => {})).rejects.toThrow(
      "the node's PDS is down.",
    );
    const rkey = await blobCid(enc.encode(FILES["bundle.json"]));
    expect(writtenRecord(NODE, PREVIEW.id)).toBe(
      `at://did:plc:alice/dev.khimani.atelier.run/${rkey}`,
    );
    const out = await publish(fakeSession(second), NODE, PREVIEW, () => {});
    expect(second[2].body).toEqual(first[2].body);
    expect(out.key).toBe(`did:plc:alice/${rkey}`);
    expect(writtenRecord(NODE, PREVIEW.id)).toBeNull();
  });

  it("asks the registry to index the record when the attestation request fails, and still reports the attestation's error", async () => {
    const { posted } = serveNodeAndRegistry({
      attest: () => Response.json({ detail: "the node is unreachable" }, { status: 502 }),
    });
    await expect(publish(fakeSession([]), NODE, PREVIEW, () => {})).rejects.toThrow(
      "the node is unreachable.",
    );
    expect(posted).toEqual([`${NODE}/api/node/runs/${PREVIEW.id}/attest`, "/api/index"]);
  });

  it("still reports the attestation's error when the registry cannot be reached either", async () => {
    serveNodeAndRegistry({
      attest: () => Response.json({ detail: "the node is unreachable" }, { status: 502 }),
      index: () => {
        throw new Error("network down");
      },
    });
    await expect(publish(fakeSession([]), NODE, PREVIEW, () => {})).rejects.toThrow(
      "the node is unreachable.",
    );
  });

  it("stores the written record with a schema version, and reads the bare address an older version stored", async () => {
    serveNodeAndRegistry({ attest: () => Response.json({ detail: "down" }, { status: 502 }) });
    await publish(fakeSession([]), NODE, PREVIEW, () => {}).catch(() => {});
    const key = `atelier.written.${NODE}/${PREVIEW.id}`;
    const stored = JSON.parse(store.get(key) as string);
    expect(stored.schema_version).toBe(1);
    expect(writtenRecord(NODE, PREVIEW.id)).toBe(stored.uri);
    store.set(key, "at://did:plc:alice/dev.khimani.atelier.run/older");
    expect(writtenRecord(NODE, PREVIEW.id)).toBe(
      "at://did:plc:alice/dev.khimani.atelier.run/older",
    );
  });

  it("is complete only when the node has attested the record and the registry took it", () => {
    const done = {
      uri: "at://x/y/z",
      cid: "c",
      key: "k",
      attestation: { state: "written", uri: "at://n/a/z", error: null },
      indexError: null,
    } as const;
    expect(isComplete(done)).toBe(true);
    expect(isComplete({ ...done, attestation: { ...done.attestation, state: "queued" } })).toBe(
      false,
    );
    expect(isComplete({ ...done, indexError: "the registry is full." })).toBe(false);
  });

  it("keeps the record on file while the node has only queued its attestation", async () => {
    serveNodeAndRegistry({
      attest: () => Response.json({ state: "queued", uri: null, error: "the PDS is down" }),
    });
    const out = await publish(fakeSession([]), NODE, PREVIEW, () => {});
    expect(out.attestation).toEqual({ state: "queued", uri: null, error: "the PDS is down" });
    expect(writtenRecord(NODE, PREVIEW.id)).not.toBeNull();
  });

  it("reports an index the registry refused as published but not indexed", async () => {
    serveNodeAndRegistry({
      index: () => Response.json({ detail: "the record names an unknown node" }, { status: 422 }),
    });
    const out = await publish(fakeSession([]), NODE, PREVIEW, () => {});
    expect(out.indexError).toBe("the record names an unknown node.");
  });

  it.each([
    ["no licence", { ...PREVIEW, license: null }],
    ["a licence the app does not offer", { ...PREVIEW, license: "WTFPL" }],
    ["no publication row", { ...PREVIEW, node: null, created_at: null }],
  ])("does not start with %s", async (_name, preview) => {
    const { fetched } = serveNodeAndRegistry();
    await expect(publish(fakeSession([]), NODE, preview, () => {})).rejects.toThrow(
      "Choose a licence first.",
    );
    expect(fetched).toEqual([]);
  });

  it("refuses a record the lexicon would refuse before anything is uploaded", async () => {
    const calls: Call[] = [];
    serveNodeAndRegistry();
    await expect(
      publish(fakeSession(calls), NODE, { ...PREVIEW, node: "not a did" }, () => {}),
    ).rejects.toThrow("node");
    expect(calls).toEqual([]);
  });

  it("stops before uploading when a file is not the size the node declared", async () => {
    const calls: Call[] = [];
    serveNodeAndRegistry({ files: { ...FILES, "events.jsonl": "short" } });
    await expect(publish(fakeSession(calls), NODE, PREVIEW, () => {})).rejects.toThrow(
      "events.jsonl",
    );
    expect(calls).toEqual([]);
  });

  it("writes nothing when the node does not attest for the account", async () => {
    const calls: Call[] = [];
    serveNodeAndRegistry({ allowed: false });
    await expect(publish(fakeSession(calls), NODE, PREVIEW, () => {})).rejects.toThrow(
      "This node does not attest runs for your account yet",
    );
    expect(calls).toEqual([]);
    expect(writtenRecord(NODE, PREVIEW.id)).toBeNull();
  });
});

describe("watchWritten", () => {
  it("reports a record another tab wrote for this run, until unsubscribed", () => {
    const listeners = new Set<(e: StorageEvent) => void>();
    vi.stubGlobal("window", {
      addEventListener: (_: string, l: (e: StorageEvent) => void) => listeners.add(l),
      removeEventListener: (_: string, l: (e: StorageEvent) => void) => listeners.delete(l),
    });
    const uri = "at://did:plc:alice/x/y";
    vi.stubGlobal("localStorage", {
      getItem: () => JSON.stringify({ schema_version: 1, uri }),
    });
    const seen: (string | null)[] = [];
    const stop = watchWritten(NODE, PREVIEW.id, (u) => seen.push(u));
    const fire = (key: string | null) => {
      for (const l of listeners) l({ key } as StorageEvent);
    };
    fire("atelier.written.other/run");
    fire(`atelier.written.${NODE}/${PREVIEW.id}`);
    stop();
    fire(null);
    expect(seen).toEqual([uri]);
  });
});

describe("blobLimit", () => {
  it("reads the largest blob the PDS takes from describeServer", async () => {
    const { fetched } = serveNodeAndRegistry();
    expect(await blobLimit(fakeSession([]))).toBe(5_000_000);
    expect(fetched).toEqual(["https://pds.example/xrpc/com.atproto.server.describeServer"]);
  });
});
