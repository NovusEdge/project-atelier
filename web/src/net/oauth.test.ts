import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { clientId, SCOPE, sessionEnded, sessionQuery, watchSession } from "./oauth";

describe("session expiry", () => {
  it("marks the session query stale when the client reports the session deleted", () => {
    const queryClient = new QueryClient();
    queryClient.setQueryData(sessionQuery.queryKey, null);
    const stop = watchSession(queryClient);
    sessionEnded();
    expect(queryClient.getQueryState(sessionQuery.queryKey)?.isInvalidated).toBe(true);
    stop();
  });

  it("stops listening once the watcher is stopped", () => {
    const queryClient = new QueryClient();
    queryClient.setQueryData(sessionQuery.queryKey, null);
    watchSession(queryClient)();
    sessionEnded();
    expect(queryClient.getQueryState(sessionQuery.queryKey)?.isInvalidated).toBe(false);
  });
});

describe("clientId", () => {
  it("is the registry's metadata document in production", () => {
    expect(clientId("https://atelier.example", false)).toBe(
      "https://atelier.example/oauth-client-metadata.json",
    );
  });

  it("is a loopback client in development, redirecting to 127.0.0.1", () => {
    const id = new URL(clientId("http://localhost:5173", true));
    expect(id.origin).toBe("http://localhost");
    expect(id.searchParams.get("redirect_uri")).toBe("http://127.0.0.1:5173/oauth/callback");
    expect(id.searchParams.get("scope")).toBe(SCOPE);
  });

  it("asks to write run records and upload blobs, and nothing else", () => {
    expect(SCOPE).toBe("atproto repo:dev.khimani.atelier.run blob:*/*");
  });
});
