import { createFileRoute, redirect } from "@tanstack/react-router";
import { initOnce, sessionQuery } from "../net/oauth";

/** Where the PDS sends the browser back after sign-in. init() reads its answer from the address. */
export const Route = createFileRoute("/oauth/callback")({
  loader: async ({ context }) => {
    let result: Awaited<ReturnType<typeof initOnce>>;
    try {
      result = await initOnce();
    } catch {
      // The person refused, or the server did. A flag and not the message: an address is not a
      // place to take text for the page from.
      throw redirect({ to: "/sign-in", search: { failed: true } });
    }
    context.queryClient.setQueryData(sessionQuery.queryKey, result?.session ?? null);
    const state = result && "state" in result ? result.state : null;
    // Only a path on this site, so a crafted state cannot send the browser elsewhere.
    throw redirect({ href: state && /^\/(?!\/)/.test(state) ? state : "/publish" });
  },
});
