import { readFileSync } from "node:fs";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRouter, RouterProvider } from "@tanstack/react-router";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { RunStatus } from "../bundle/types";
import { routeTree } from "../routeTree.gen";
import { FIXTURE_IDS, fixtureEnding } from "../testing/fixtures";

const FIXTURES = new URL("../../../fixtures/", import.meta.url);
const APP_HTML = new Response("<!doctype html>", { headers: { "content-type": "text/html" } });

/** Answers like the dev server: a file under fixtures/, or the app's own HTML for anything else. */
function serve(hidden: string[] = []) {
  vi.stubGlobal("fetch", async (url: string) => {
    if (hidden.includes(url)) return APP_HTML.clone();
    try {
      const body = readFileSync(new URL(`.${url}`, FIXTURES), "utf8");
      const type = url.endsWith(".json") ? "application/json" : "application/octet-stream";
      return new Response(body, { headers: { "content-type": type } });
    } catch {
      return APP_HTML.clone();
    }
  });
}

async function visit(path: string): Promise<string> {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createRouter({
    routeTree,
    context: { queryClient },
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  await router.load();
  return renderToStaticMarkup(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

const KEY = "did:plc:abc123/bafkreihdizbsainqif4vddmwctzvmdgnoe2uutxbaho4xcj5nfm2tvrqdq";

function networkStatus(over: Partial<RunStatus> = {}): RunStatus {
  return {
    uri: "at://did:plc:abc123/dev.khimani.atelier.run/bafkreihdizbsainqif4vddmwctzvmdgnoe2uutxbaho4xcj5nfm2tvrqdq",
    cid: "bafyreidkjtvnkamj2t3fyt5j7jbvsufjmh5vc4ljsiyxyo75yfay27vhja",
    key: KEY,
    state: "accepted",
    reason: null,
    attestation: "attested",
    attestation_uri:
      "at://did:plc:node/dev.khimani.atelier.attestation/bafkreihdizbsainqif4vddmwctzvmdgnoe2uutxbaho4xcj5nfm2tvrqdq",
    publisher: "did:plc:abc123",
    node: "did:plc:node",
    license: "CC-BY-4.0",
    fork_of: null,
    reproduces: null,
    forks: [],
    reproductions: [],
    ...over,
  };
}

/** Answers like the registry for one published run whose files are a fixture's. Returns every URL fetched. */
function servePublished(status: RunStatus): string[] {
  const fetched: string[] = [];
  const fixtureId = fixtureEnding("-example-web-only").bundle.id;
  vi.stubGlobal("fetch", async (url: string) => {
    fetched.push(url);
    if (url === `/api/runs/${KEY}`) return Response.json(status);
    const prefix = `/runs/${KEY}/`;
    if (!url.startsWith(prefix)) return APP_HTML.clone();
    const body = readFileSync(
      new URL(`./runs/${fixtureId}/${url.slice(prefix.length)}`, FIXTURES),
      "utf8",
    );
    return new Response(body, { headers: { "content-type": "application/json" } });
  });
  return fetched;
}

afterEach(() => vi.unstubAllGlobals());

describe("the record page", () => {
  it("lists every run with a link to its page", async () => {
    serve();
    const html = await visit("/");
    for (const id of FIXTURE_IDS) expect(html).toContain(`href="/run/${id}"`);
  });

  it("links a published run by its key", async () => {
    const index = JSON.parse(readFileSync(new URL("./runs/index.json", FIXTURES), "utf8"));
    const row = { ...index.runs[0], key: KEY };
    vi.stubGlobal("fetch", async () => Response.json({ schema_version: 1, runs: [row] }));
    expect(await visit("/")).toContain(`href="/run/${KEY.replaceAll(":", "%3A")}"`);
  });

  it("links a row written before rows had a key by its id", async () => {
    const index = JSON.parse(readFileSync(new URL("./runs/index.json", FIXTURES), "utf8"));
    const { key: _key, ...older } = index.runs[0];
    vi.stubGlobal("fetch", async () => Response.json({ schema_version: 1, runs: [older] }));
    expect(await visit("/")).toContain(`href="/run/${older.id}"`);
  });

  it("marks the one run that has a video", async () => {
    serve();
    const html = await visit("/");
    expect(html.match(/· video/g)).toHaveLength(1);
  });

  it("says where each run came from", async () => {
    serve();
    const html = await visit("/");
    expect(html.match(/· example ·/g)).toHaveLength(FIXTURE_IDS.length);
  });

  it("says that nothing is published when there is no index", async () => {
    serve(["/runs/index.json"]);
    expect(await visit("/")).toContain("No run has been published yet.");
  });

  it("names the format version of an index it cannot read and shows nothing from it", async () => {
    const index = { schema_version: 2, runs: [{ question: "A question from the file" }] };
    vi.stubGlobal(
      "fetch",
      async () =>
        new Response(JSON.stringify(index), { headers: { "content-type": "application/json" } }),
    );
    const html = await visit("/");
    expect(html).toContain("The record could not be shown");
    expect(html).toContain("format version 2");
    expect(html).not.toContain("A question from the file");
  });
});

describe("the run page", () => {
  it("shows the run at its address", async () => {
    serve();
    const { bundle } = fixtureEnding("-example-web-only");
    const html = await visit(`/run/${bundle.id}`);
    expect(html).toContain('data-section="report"');
    expect(html).toContain("3 web calls");
  });

  it("says there is nothing at the address of a run that does not exist", async () => {
    serve();
    expect(await visit("/run/2026-12-04-no-such-run-0000")).toContain("Nothing at this address");
  });

  it("does not fetch for an address that cannot be a run id", async () => {
    const fetched = vi.fn(async () => APP_HTML.clone());
    vi.stubGlobal("fetch", fetched);
    expect(await visit("/run/Not_A_Run")).toContain("Nothing at this address");
    expect(fetched).not.toHaveBeenCalled();
  });
});

describe("a published run", () => {
  it("shows who published it and that its node attested it", async () => {
    servePublished(networkStatus());
    const html = await visit(`/run/${KEY}`);
    expect(html).toContain('data-section="network"');
    expect(html).toContain("Attested by the node that ran it");
    expect(html).toContain("Published by did:plc:abc123");
    expect(html).toContain('data-section="report"');
  });

  it("says when a run still awaits its attestation", async () => {
    servePublished(networkStatus({ attestation: "awaiting", attestation_uri: null }));
    expect(await visit(`/run/${KEY}`)).toContain("Awaiting attestation from the node that ran it");
  });

  it("links a fork to the run it came from", async () => {
    servePublished(networkStatus({ fork_of: "did:plc:bob/bafkreix" }));
    expect(await visit(`/run/${KEY}`)).toContain('href="/run/did%3Aplc%3Abob/bafkreix"');
  });

  it("shows why a run was refused and fetches none of its files", async () => {
    const fetched = servePublished(
      networkStatus({ state: "refused", reason: "the bundle has no licence", attestation: null }),
    );
    const html = await visit(`/run/${KEY}`);
    expect(html).toContain("the bundle has no licence");
    expect(fetched.filter((url) => url.startsWith("/runs/"))).toEqual([]);
  });

  it("marks a withdrawn run and stops naming a deleted publisher", async () => {
    servePublished(networkStatus({ state: "withdrawn", publisher: null }));
    const html = await visit(`/run/${KEY}`);
    expect(html).toContain("Withdrawn by its publisher");
    expect(html).toContain("an account that no longer exists");
    expect(html).not.toContain("Published by did:plc:abc123");
  });
});
