import { readFileSync } from "node:fs";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRouter, RouterProvider } from "@tanstack/react-router";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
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

afterEach(() => vi.unstubAllGlobals());

describe("the record page", () => {
  it("lists every run with a link to its page", async () => {
    serve();
    const html = await visit("/");
    for (const id of FIXTURE_IDS) expect(html).toContain(`href="/run/${id}"`);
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
