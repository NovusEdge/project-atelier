import { initialState, type RunState, reduce } from "./reduce";
import type { Bundle, Job, Media, Metric, RunEvent } from "./types";

/** Milliseconds since the epoch. Fractions past milliseconds are cut, because only V8 is known to read them. */
export function ms(ts: string): number {
  return Date.parse(ts.replace(/(\.\d{3})\d+/, "$1"));
}

export type Timeline = { start: number; end: number; eventMs: number[] };

export function timeline(bundle: Bundle, events: RunEvent[]): Timeline {
  const eventMs = events.map((e) => ms(e.ts));
  const first = eventMs[0] ?? ms(bundle.created_at);
  const last = eventMs.at(-1) ?? first;
  return {
    start: Math.min(first, bundle.started_at ? ms(bundle.started_at) : first),
    end: Math.max(last, bundle.ended_at ? ms(bundle.ended_at) : last),
    eventMs,
  };
}

export type ExperimentAt = {
  id: string;
  title: string;
  measures: string;
  hypothesis_id: string | null;
  status: string;
  /** Null at the end of the run when the record holds no entry for the experiment. */
  gpuSeconds: number | null;
};

export type JobAt = Job & { state: "running" | "exited" };

export type View = {
  /** True once the replay has reached the end of the run: the view is then the bundle's final record. */
  atEnd: boolean;
  /** Events up to this moment, oldest first. */
  shown: RunEvent[];
  state: RunState;
  experiments: ExperimentAt[];
  metrics: Metric[];
  jobs: JobAt[];
  media: Media[];
};

function metricsAt(bundle: Bundle, state: RunState): Metric[] {
  const recorded = new Map(bundle.metrics.map((m) => [m.id, m]));
  return Object.entries(state.metrics).map(([id, value]) => {
    const known = recorded.get(id);
    if (known) return { ...known, value };
    const cut = id.indexOf(":");
    return {
      id,
      experiment_id: id.slice(0, cut),
      name: id.slice(cut + 1),
      value,
      baseline: null,
      job_id: null,
    };
  });
}

function experimentsAt(bundle: Bundle, state: RunState, atEnd: boolean): ExperimentAt[] {
  const final = new Map(bundle.experiments.map((e) => [e.id, e]));
  const planned = new Map(bundle.plan.experiments.map((e) => [e.id, e]));
  const ids = new Set([...planned.keys(), ...final.keys(), ...Object.keys(state.experiments)]);
  return [...ids].map((id) => {
    const plan = planned.get(id);
    const live = state.experiments[id];
    const record = final.get(id);
    return {
      id,
      title: plan?.title ?? id,
      measures: plan?.measures ?? "",
      hypothesis_id: plan?.hypothesis_id ?? null,
      // A planned experiment with no record and no event was never started: once the run is over
      // it is "not run", since "pending" would say the run is still going.
      status: atEnd ? (record?.status ?? live?.status ?? "not run") : (live?.status ?? "pending"),
      gpuSeconds: atEnd
        ? (record?.gpu_seconds ?? null)
        : (live?.gpuSeconds ?? 0) + (live?.gpuLive ?? 0),
    };
  });
}

/** What the run page shows at moment `t`, in milliseconds since the epoch. */
export function viewAt(bundle: Bundle, events: RunEvent[], tl: Timeline, t: number): View {
  const atEnd = t >= tl.end;
  let n = 0;
  while (n < tl.eventMs.length && tl.eventMs[n] <= t) n++;
  const shown = events.slice(0, n);
  const state = shown.reduce(reduce, initialState);

  const jobs: JobAt[] = [];
  const exited = new Set<string>();
  for (const job of bundle.jobs) {
    const started = job.started_at ? ms(job.started_at) <= t : atEnd;
    if (!started) continue;
    const ended = job.ended_at !== null && ms(job.ended_at) <= t;
    if (ended) exited.add(job.id);
    jobs.push({ ...job, state: ended ? "exited" : "running" });
  }

  return {
    atEnd,
    shown,
    state,
    experiments: experimentsAt(bundle, state, atEnd),
    metrics: atEnd ? bundle.metrics : metricsAt(bundle, state),
    jobs,
    media: bundle.media.filter((m) => atEnd || (m.job_id !== null && exited.has(m.job_id))),
  };
}
