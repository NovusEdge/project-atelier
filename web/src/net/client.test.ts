import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type Options = { onSessionDeleted?: () => void };
let captured: Options | undefined;

vi.mock("@atproto/oauth-client-browser", () => ({
  BrowserOAuthClient: {
    load: async (options: Options) => {
      captured = options;
      return { init: async () => ({ session: { did: "did:plc:abc123" } }) };
    },
  },
}));

beforeEach(() => {
  captured = undefined;
  vi.resetModules();
  vi.stubGlobal("window", { location: { origin: "http://localhost:5173" } });
});

afterEach(() => vi.unstubAllGlobals());

describe("the OAuth client's session-deleted hook", () => {
  it("leaves nobody signed in on the next read of the session", async () => {
    const { sessionQuery } = await import("./oauth");
    const queryClient = new QueryClient();
    expect((await queryClient.fetchQuery(sessionQuery))?.did).toBe("did:plc:abc123");

    captured?.onSessionDeleted?.();

    const again = await queryClient.fetchQuery({ ...sessionQuery, staleTime: 0 });
    expect(again).toBeNull();
  });
});
