import { QueryClient } from "@tanstack/react-query";
import { isRedirect } from "@tanstack/react-router";
import { describe, expect, it, vi } from "vitest";
import { Route } from "../routes/oauth.callback";

vi.mock("./oauth", async (original) => ({
  ...(await original<typeof import("./oauth")>()),
  initOnce: () => Promise.reject(new Error("access_denied")),
}));

describe("the OAuth callback", () => {
  it("sends a refused sign-in to the sign-in page with the reason", async () => {
    const loader = Route.options.loader as (args: unknown) => Promise<unknown>;
    const thrown: unknown = await loader({ context: { queryClient: new QueryClient() } }).catch(
      (e) => e,
    );
    expect(isRedirect(thrown)).toBe(true);
    expect((thrown as { options: unknown }).options).toMatchObject({
      to: "/sign-in",
      search: { failed: true },
    });
  });
});
