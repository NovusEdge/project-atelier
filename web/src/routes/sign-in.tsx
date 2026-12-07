import { createFileRoute } from "@tanstack/react-router";
import { SignInForm } from "../net/sign-in";

const text = (value: unknown) => (typeof value === "string" ? value : undefined);

export const Route = createFileRoute("/sign-in")({
  validateSearch: (search: Record<string, unknown>): { returnTo?: string; failed?: true } => ({
    returnTo: text(search.returnTo),
    failed: search.failed === true ? true : undefined,
  }),
  component: SignInPage,
});

function SignInPage() {
  const { returnTo, failed } = Route.useSearch();
  return (
    <div className="band">
      <div className="inner grid grid-cols-1 gap-6 pt-28">
        <h1 className="text-4xl">Sign in</h1>
        <p className="text-ink-2">
          Use your AT Protocol handle. Your own server asks you to approve Atelier.
        </p>
        <SignInForm returnTo={returnTo} failed={failed} />
      </div>
    </div>
  );
}
