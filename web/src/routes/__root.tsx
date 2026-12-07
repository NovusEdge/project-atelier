import { type QueryClient, useQuery } from "@tanstack/react-query";
import { createRootRouteWithContext, Link, Outlet } from "@tanstack/react-router";
import { lazy, Suspense } from "react";
import { projectsQuery } from "../api/client";
import { SignIn } from "../net/sign-in";

// import.meta.env.DEV is replaced at build time, so the branch and the package drop out of a
// build. Agentation is a development tool this project does not ship: scripts/check-dist.mjs fails
// the build if it is there.
const Agentation = import.meta.env.DEV
  ? lazy(() => import("agentation").then((m) => ({ default: m.Agentation })))
  : null;

/** Shown only once a node has answered at /api: the registry's site and a static host have none,
 * and the same build serves them. One probe, kept for a minute, with no retry. */
function ProjectsLink() {
  const probe = useQuery({ ...projectsQuery(false), staleTime: 60_000 });
  if (!probe.isSuccess) return null;
  return (
    <Link to="/projects" activeProps={{ className: "is-on" }}>
      Projects
    </Link>
  );
}

export const Route = createRootRouteWithContext<{ queryClient: QueryClient }>()({
  component: () => (
    <>
      <nav className="nav" aria-label="Main">
        <Link to="/" className="wordmark shrink-0 whitespace-nowrap">
          Atelier
        </Link>
        <div className="nav-links min-w-0 overflow-x-auto">
          <Link to="/" activeProps={{ className: "is-on" }}>
            Record
          </Link>
          <ProjectsLink />
          <Link to="/publish" activeProps={{ className: "is-on" }}>
            Publish
          </Link>
        </div>
        <SignIn />
      </nav>
      <main>
        <Outlet />
      </main>
      {Agentation && (
        <Suspense fallback={null}>
          <Agentation webhookUrl={import.meta.env.VITE_AGENTATION_WEBHOOK} />
        </Suspense>
      )}
    </>
  ),
  notFoundComponent: () => (
    <div className="band">
      <div className="inner grid grid-cols-1 gap-4 pt-28">
        <h1 className="text-4xl">Nothing at this address</h1>
        <p className="text-ink-2">The link may be old, or the run was never published.</p>
        <p>
          <Link to="/" className="linkish">
            Go to the record
          </Link>
        </p>
      </div>
    </div>
  ),
});
