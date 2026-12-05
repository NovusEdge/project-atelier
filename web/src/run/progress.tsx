import { citeAnchor } from "../bundle/cites";
import { clockText } from "../bundle/clock";
import { mediaUrl } from "../bundle/load";
import { ms, type Timeline, type View } from "../bundle/timeline";
import type { Bundle } from "../bundle/types";
import { NOT_RECORDED, num, seconds } from "./format";

export function TracksSection({ bundle, view }: { bundle: Bundle; view: View }) {
  return (
    <section data-section="tracks" className="grid grid-cols-1 gap-6">
      <h2 className="text-3xl">Agents</h2>
      <ul className="grid grid-cols-1 gap-0">
        {bundle.tracks.map((track) => {
          const last = view.state.activity[track.id];
          return (
            <li key={track.id} className="row">
              <div className="grid grid-cols-1 gap-1">
                <p>
                  {track.title}{" "}
                  <span className="label text-ink-3">
                    {track.agent.harness}, model {track.agent.model ?? NOT_RECORDED}
                  </span>
                </p>
                {last && (
                  <p className="line-clamp-2 text-ink-2">
                    {last.name && <span className="label mr-2 text-ink-3">{last.name}</span>}
                    {last.message}
                  </p>
                )}
              </div>
              <span className="chip">{track.id}</span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export function ExperimentsSection({ view }: { view: View }) {
  return (
    <section data-section="experiments" className="grid grid-cols-1 gap-6">
      <h2 className="text-3xl">Experiments</h2>
      {view.experiments.length === 0 && (
        <p className="text-ink-3">The plan lists no experiments.</p>
      )}
      <ul className="grid grid-cols-1 gap-8">
        {view.experiments.map((experiment) => {
          const metrics = view.metrics.filter((m) => m.experiment_id === experiment.id);
          // The hackathon site left some experiments "running" in the record of a finished run.
          const open = experiment.status === "running";
          const status = open && view.atEnd ? "never closed" : experiment.status;
          return (
            <li
              key={experiment.id}
              data-experiment={experiment.id}
              className="grid grid-cols-1 gap-0"
            >
              <div className="row">
                <p>
                  <span className="chip mr-3">{experiment.id}</span>
                  {experiment.title}
                  {experiment.measures && (
                    <span className="label ml-3 text-ink-3">measures {experiment.measures}</span>
                  )}
                </p>
                <span className="label tabular-nums text-ink-3">
                  GPU {seconds(experiment.gpuSeconds)}
                </span>
                <span className={open && !view.atEnd ? "chip on" : "chip"}>{status}</span>
              </div>
              {metrics.map((metric) => (
                <div key={metric.id} id={citeAnchor(metric.id)} className="row pl-6">
                  <span className="font-mono text-[15px]">{metric.name}</span>
                  {metric.baseline !== null && (
                    <span className="label tabular-nums text-ink-3">
                      baseline {num(metric.baseline)}
                    </span>
                  )}
                  <span className="label text-ink-3">
                    {metric.job_id ? `from ${metric.job_id}` : "no job recorded"}
                  </span>
                  <span className="tabular-nums">{num(metric.value)}</span>
                </div>
              ))}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export function JobsSection({ view }: { view: View }) {
  // A web call is stored as a job whose experiment is "web", which is no experiment of the plan.
  const web = view.jobs.filter((job) => job.kind === "web");
  const jobs = view.jobs.filter((job) => job.kind !== "web");
  return (
    <section data-section="jobs" className="grid grid-cols-1 gap-6">
      <h2 className="text-3xl">Jobs</h2>
      {view.jobs.length === 0 && <p className="text-ink-3">No job has started yet.</p>}
      <ul className="grid grid-cols-1 gap-0">
        {jobs.map((job) => (
          <li key={job.id} data-job={job.id} className="row">
            <code className="truncate font-mono text-[15px]">{job.command}</code>
            <span className="label text-ink-3">
              {job.id} · {job.experiment_id} · {job.kind}
            </span>
            <span className={job.state === "running" ? "chip on" : "chip"}>
              {job.state === "running"
                ? "running"
                : job.exit_code === null
                  ? "exit not recorded"
                  : `exit ${job.exit_code}`}
            </span>
          </li>
        ))}
      </ul>
      {web.length > 0 && (
        <details data-section="web-calls">
          <summary className="linkish">
            {web.length} web {web.length === 1 ? "call" : "calls"}
          </summary>
          <ul className="grid grid-cols-1 gap-0">
            {web.map((job) => (
              <li key={job.id} className="row">
                <code className="truncate font-mono text-[15px]">{job.command}</code>
                <span className="chip">
                  {job.exit_code === 0 ? "ok" : `exit ${job.exit_code ?? NOT_RECORDED}`}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

export function MediaSection({ bundle, view }: { bundle: Bundle; view: View }) {
  if (view.media.length === 0) return null;
  return (
    <section data-section="media" className="grid grid-cols-1 gap-6">
      <h2 className="text-3xl">Videos and files</h2>
      <ul className="grid grid-cols-1 gap-6 sm:grid-cols-2">
        {view.media.map((media) => {
          const url = mediaUrl(bundle.id, media.path);
          const video = /\.(mp4|webm)$/.test(media.path);
          return (
            <li key={media.path} className="grid grid-cols-1 gap-2">
              {url && video && (
                // biome-ignore lint/a11y/useMediaCaption: a rendered simulation has no speech to caption
                <video controls preload="metadata" src={url} className="w-full rounded-board" />
              )}
              {url && !video && (
                <a href={url} className="underline">
                  {media.name}
                </a>
              )}
              <p className="label text-ink-3">
                {media.experiment_id} · {media.name}
                {media.job_id ? ` · from ${media.job_id}` : ""}
              </p>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export function LogSection({ tl, view }: { tl: Timeline; view: View }) {
  return (
    <section data-section="log" className="grid grid-cols-1 gap-6">
      <h2 className="text-3xl">Log</h2>
      {view.shown.length === 0 && <p className="text-ink-3">Nothing has happened yet.</p>}
      <ol className="grid max-h-[28rem] gap-0 overflow-y-auto">
        {view.shown.map((event) => (
          <li key={event.seq} data-type={event.type} className="row">
            <span className="break-words text-[15px]">{event.message || event.type}</span>
            <span className="label text-ink-3">
              {event.source} · {event.name ?? event.type}
            </span>
            <span className="label tabular-nums text-ink-3">
              {clockText(ms(event.ts) - tl.start)}
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}
