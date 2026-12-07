import type { OAuthSession } from "@atproto/oauth-client-browser";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRouter, RouterProvider } from "@tanstack/react-router";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { routeTree } from "../routeTree.gen";
import { sessionQuery } from "./oauth";

async function visit(path: string, session: OAuthSession | null): Promise<string> {
  const queryClient = new QueryClient();
  queryClient.setQueryData(sessionQuery.queryKey, session);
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

const SIGNED_IN = { did: "did:plc:abc123" } as unknown as OAuthSession;

describe("the nav's sign-in item", () => {
  it("links to the sign-in page, carrying the page to come back to", async () => {
    expect(await visit("/", null)).toContain('href="/sign-in?returnTo=%2F"');
  });

  it("does not ask to come back to the sign-in page itself", async () => {
    const html = await visit("/sign-in?returnTo=%2Frun%2Fx", null);
    expect(html).toContain('href="/sign-in"');
  });

  it("is a sign-out control with the account in its title when signed in", async () => {
    const html = await visit("/sign-in", SIGNED_IN);
    expect(html).toContain('title="did:plc:abc123"');
    expect(html).toContain("Sign out");
  });
});

describe("the sign-in page", () => {
  it("asks for a handle when nobody is signed in", async () => {
    expect(await visit("/sign-in", null)).toContain('aria-label="Your handle"');
  });

  it("shows the whole account when signed in", async () => {
    const html = await visit("/sign-in", SIGNED_IN);
    expect(html).toContain("did:plc:abc123");
    expect(html).not.toContain('aria-label="Your handle"');
  });

  it("says a sign-in did not finish, in words of its own", async () => {
    expect(await visit("/sign-in?failed=true", null)).toContain("Sign-in did not finish.");
  });

  it("shows nothing that the address supplies", async () => {
    const html = await visit("/sign-in?error=Your%20account%20is%20closed&failed=true", null);
    expect(html).not.toContain("account is closed");
  });
});
