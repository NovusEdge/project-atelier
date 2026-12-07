import type { OAuthSession } from "@atproto/oauth-client-browser";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRouter, RouterProvider } from "@tanstack/react-router";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { routeTree } from "../routeTree.gen";
import { PREVIEW } from "../testing/net";
import { sessionQuery } from "./oauth";

const KNOWN = "https://known.example";

async function visit(path: string, preset: [readonly unknown[], unknown][] = []): Promise<string> {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  queryClient.setQueryData(sessionQuery.queryKey, {
    did: "did:plc:alice",
  } as unknown as OAuthSession);
  for (const [key, data] of preset) queryClient.setQueryData(key, data);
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

let fetched: string[];

beforeEach(() => {
  fetched = [];
  vi.stubGlobal("fetch", async (url: string) => {
    fetched.push(url);
    return Response.json({});
  });
  vi.stubGlobal("localStorage", {
    getItem: () => JSON.stringify([KNOWN]),
    setItem: () => {},
  });
});

afterEach(() => vi.unstubAllGlobals());

describe("the publish page", () => {
  it("offers Rebuild until a record is written", async () => {
    const at = `/publish/${PREVIEW.id}?node=${encodeURIComponent(KNOWN)}`;
    const preset: [readonly unknown[], unknown][] = [
      [["preview", KNOWN, PREVIEW.id], { ...PREVIEW, can_rebuild: true }],
    ];
    expect(await visit(at, preset)).toContain("Rebuild from the node");
    vi.stubGlobal("localStorage", {
      getItem: (key: string) =>
        key.startsWith("atelier.written.")
          ? JSON.stringify({ schema_version: 1, uri: "at://did:plc:alice/x/y" })
          : JSON.stringify([KNOWN]),
      setItem: () => {},
    });
    expect(await visit(at, preset)).not.toContain("Rebuild from the node");
  });

  it.each([
    ["a node that is not on the list", "?node=https%3A%2F%2Fevil.example"],
    ["a node written as a scheme-relative address", "?node=%2F%2Fevil.example"],
    ["an empty node", "?node="],
  ])("shows nothing from %s and fetches nothing", async (_name, search) => {
    const html = await visit(`/publish/some-run${search}`);
    expect(html).toContain("This node is not in your list");
    expect(html).toContain('href="/nodes"');
    expect(fetched).toEqual([]);
  });

  it("names the node it reads the run from when the node is on the list", async () => {
    const html = await visit(`/publish/some-run?node=${encodeURIComponent(KNOWN)}`);
    expect(html).not.toContain("This node is not in your list");
    expect(html).toContain(KNOWN);
  });
});
