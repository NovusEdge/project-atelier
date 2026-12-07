import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation } from "@tanstack/react-router";
import { type FormEvent, useEffect, useState } from "react";
import { sessionQuery, signIn, watchSession } from "./oauth";

/** The nav's one sign-in item: a link to the sign-in page, or a sign-out control. */
export function SignIn() {
  const session = useQuery(sessionQuery);
  const queryClient = useQueryClient();
  const location = useLocation();
  useEffect(() => watchSession(queryClient), [queryClient]);
  if (session.isPending) return null;
  const current = session.data;
  if (current) {
    const signOut = async () => {
      await current.signOut();
      queryClient.setQueryData(sessionQuery.queryKey, null);
    };
    return (
      <div className="nav-links">
        <button type="button" title={current.did} onClick={signOut}>
          Sign out
        </button>
      </div>
    );
  }
  const onSignInPage = location.pathname === "/sign-in";
  return (
    <div className="nav-links">
      <Link
        to="/sign-in"
        search={onSignInPage ? {} : { returnTo: location.pathname + location.searchStr }}
        activeProps={{ className: "is-on" }}
      >
        Sign in
      </Link>
    </div>
  );
}

const DID_NOT_FINISH = "Sign-in did not finish. The server refused it, or it was cancelled.";

/** The handle form, or the signed-in account in full. `returnTo` is where the callback sends the
 * person afterwards. */
export function SignInForm({ returnTo, failed }: { returnTo?: string; failed?: boolean }) {
  const session = useQuery(sessionQuery);
  const [handle, setHandle] = useState("");
  const [failure, setFailure] = useState<string | undefined>(failed ? DID_NOT_FINISH : undefined);
  if (session.isPending) return null;
  if (session.data) {
    return (
      <div className="grid grid-cols-1 gap-2">
        <p className="label">Signed in as</p>
        <p className="break-all">{session.data.did}</p>
      </div>
    );
  }
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setFailure(undefined);
    try {
      await signIn(handle.trim(), returnTo ?? "/");
    } catch (e) {
      setFailure(e instanceof Error ? e.message : String(e));
    }
  };
  return (
    <form onSubmit={submit} className="grid grid-cols-1 gap-4">
      <input
        className="input"
        aria-label="Your handle"
        placeholder="you.bsky.social"
        value={handle}
        onChange={(event) => setHandle(event.target.value)}
      />
      <div>
        <button type="submit" className="btn" disabled={handle.trim() === ""}>
          Sign in
        </button>
      </div>
      {failure && <p className="err">{failure}</p>}
    </form>
  );
}
