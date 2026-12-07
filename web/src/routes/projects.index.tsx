import { useMutation, useQueryClient, useSuspenseQuery } from "@tanstack/react-query";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import type { FormEvent } from "react";
import {
  createProject,
  deleteProject,
  type ProjectSummary,
  projectsQuery,
  updateProject,
} from "../api/client";
import { Page } from "../net/page";
import { when } from "../run/format";
import { Manage } from "../session/manage";
import { ErrorPage } from "./-error-page";

export const Route = createFileRoute("/projects/")({
  loader: ({ context }) =>
    Promise.all([
      context.queryClient.ensureQueryData(projectsQuery(false)),
      context.queryClient.ensureQueryData(projectsQuery(true)),
    ]),
  component: Projects,
  errorComponent: ({ error }) => (
    <ErrorPage title="The projects could not be shown" error={error} />
  ),
});

function Projects() {
  const active = useSuspenseQuery(projectsQuery(false)).data;
  const archived = useSuspenseQuery(projectsQuery(true)).data;
  return (
    <Page title="Projects">
      <NewProject />
      {active.length === 0 ? (
        <p data-section="empty" className="confirm max-w-[72ch]">
          No project yet. Name one above, then open a session in it.
        </p>
      ) : (
        <ProjectList projects={active} />
      )}
      {archived.length > 0 && (
        <section data-section="archived" className="grid grid-cols-1 gap-4">
          <h2 className="text-3xl">Archived</h2>
          <ProjectList projects={archived} />
        </section>
      )}
    </Page>
  );
}

function NewProject() {
  const navigate = useNavigate();
  const create = useMutation({
    mutationFn: createProject,
    onSuccess: (project) => navigate({ to: "/projects/$id", params: { id: project.id } }),
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const name = String(new FormData(event.currentTarget).get("name") ?? "").trim();
    if (name) create.mutate(name);
  };
  return (
    <form
      data-section="new-project"
      onSubmit={submit}
      className="grid max-w-[60ch] grid-cols-1 gap-2"
    >
      <input
        className="input"
        name="name"
        aria-label="Project name"
        placeholder="What the project is about"
        maxLength={200}
        required
      />
      <button type="submit" className="btn" disabled={create.isPending}>
        Create project
      </button>
      {create.error && <p className="err">{create.error.message}</p>}
    </form>
  );
}

function ProjectList({ projects }: { projects: ProjectSummary[] }) {
  const queryClient = useQueryClient();
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["projects"] });
  return (
    <ul data-section="projects" className="grid grid-cols-1 gap-0">
      {projects.map((project) => (
        <li key={project.id} className="row">
          <div className="grid grid-cols-1 gap-1">
            <Link
              to="/projects/$id"
              params={{ id: project.id }}
              className="underline wrap-anywhere"
            >
              {project.name}
            </Link>
            <p className="label text-ink-3">Created {when(project.created_at)}</p>
          </div>
          <Manage
            what="project"
            name={project.name}
            archived={project.archived}
            rename={(name) => updateProject(project.id, { name }).then(refresh)}
            setArchived={(archived) => updateProject(project.id, { archived }).then(refresh)}
            remove={() => deleteProject(project.id).then(refresh)}
          />
        </li>
      ))}
    </ul>
  );
}
