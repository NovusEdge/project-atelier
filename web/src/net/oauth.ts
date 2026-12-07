import type { BrowserOAuthClient, OAuthSession } from "@atproto/oauth-client-browser";
import { type QueryClient, queryOptions } from "@tanstack/react-query";
import * as run from "../lexicons/dev/khimani/atelier/run";

/** Write run records and upload their files, and nothing else. The registry's client metadata
 * (api/app/net/registry.py) asks for the same scope in production. */
export const SCOPE = `atproto repo:${run.$nsid} blob:*/*`;

/** The registry's metadata document, or in development a loopback client, which needs no
 * document and must redirect to 127.0.0.1 rather than localhost. */
export function clientId(origin: string, dev: boolean): string {
  if (!dev) return `${origin}/oauth-client-metadata.json`;
  const callback = `${origin.replace("//localhost", "//127.0.0.1")}/oauth/callback`;
  return `http://localhost?redirect_uri=${encodeURIComponent(callback)}&scope=${encodeURIComponent(SCOPE)}`;
}

let client: Promise<BrowserOAuthClient> | undefined;
let started: Promise<Awaited<ReturnType<BrowserOAuthClient["init"]>>> | undefined;

const sessionWatchers = new Set<() => void>();

/** The client's `onSessionDeleted` hook: the session expired or was revoked, or the person signed
 * out in another tab. The next read of the session finds nobody signed in. */
export function sessionEnded(): void {
  started = Promise.resolve(undefined);
  for (const watcher of sessionWatchers) watcher();
}

/** Makes `sessionQuery` refetch when the session ends. Returns a function that stops watching. */
export function watchSession(queryClient: QueryClient): () => void {
  const refetch = () => void queryClient.invalidateQueries({ queryKey: sessionQuery.queryKey });
  sessionWatchers.add(refetch);
  return () => void sessionWatchers.delete(refetch);
}

// Imported when first needed, which keeps the OAuth client's dependencies out of the first-load
// chunk: most visitors only read the record.
async function oauthClient(): Promise<BrowserOAuthClient> {
  client ??= import("@atproto/oauth-client-browser").then(({ BrowserOAuthClient }) =>
    BrowserOAuthClient.load({
      onSessionDeleted: sessionEnded,
      clientId: clientId(window.location.origin, import.meta.env.DEV),
      // The registry resolves handles itself. In development VITE_HANDLE_RESOLVER names the local PDS.
      handleResolver: import.meta.env.VITE_HANDLE_RESOLVER ?? window.location.origin,
      plcDirectoryUrl: import.meta.env.VITE_PLC_URL,
      allowHttp: import.meta.env.DEV,
    }),
  );
  return client;
}

/** Restores a session, or finishes a sign-in when the page is the callback. Runs once per page
 * load; a failure is not remembered, so the next call tries again. */
export function initOnce() {
  started ??= oauthClient()
    .then((c) => c.init())
    .catch((error) => {
      started = undefined;
      throw error;
    });
  return started;
}

export const sessionQuery = queryOptions({
  queryKey: ["session"],
  queryFn: async (): Promise<OAuthSession | null> => (await initOnce())?.session ?? null,
  staleTime: Number.POSITIVE_INFINITY,
});

/** Sends the browser to the person's PDS. It comes back to /oauth/callback, then to `returnTo`. */
export async function signIn(handle: string, returnTo: string): Promise<void> {
  await (await oauthClient()).signIn(handle, { state: returnTo });
}
