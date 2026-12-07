import { useRouter } from "@tanstack/react-router";
import { type ReactNode, useEffect, useState } from "react";

export function Page({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="band">
      <div className="inner grid grid-cols-1 gap-8 pb-24 pt-28">
        <h1 className="break-words text-[clamp(30px,3.6vw,52px)] leading-[1.02] tracking-[-0.04em]">
          {title}
        </h1>
        {children}
      </div>
    </div>
  );
}

/** Sends a signed-out visitor to the sign-in page, which brings them back here afterwards. */
export function SignInFirst() {
  const router = useRouter();
  // Read at the first render: React's development double-run of the effect below would otherwise
  // read the sign-in address and send the person back to the sign-in page.
  const [returnTo] = useState(
    () => router.state.location.pathname + router.state.location.searchStr,
  );
  useEffect(() => {
    void router.navigate({ to: "/sign-in", search: { returnTo }, replace: true });
  }, [router, returnTo]);
  return null;
}
