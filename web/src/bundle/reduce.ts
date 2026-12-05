import type { RunEvent } from "./types";

export type Phase = "waiting" | "running" | "finished" | "done";

export type ExperimentState = {
  status: string;
  /** GPU seconds of the jobs that have ended. */
  gpuSeconds: number;
  /** GPU seconds of the job still running, from its last heartbeat. */
  gpuLive: number;
};

export type Activity = { ts: string; type: string; name: string | null; message: string };

export type RunState = {
  /** The last event applied, 0 before the first. */
  seq: number;
  phase: Phase;
  experiments: Record<string, ExperimentState>;
  /** Latest value of each metric, keyed `<experiment>:<name>` like the bundle's metric ids. */
  metrics: Record<string, number>;
  /** The last thing each track's agent said or did. */
  activity: Record<string, Activity>;
};

export const initialState: RunState = {
  seq: 0,
  phase: "waiting",
  experiments: {},
  metrics: {},
  activity: {},
};

const NEW_EXPERIMENT: ExperimentState = { status: "running", gpuSeconds: 0, gpuLive: 0 };

/**
 * Applies one event. A live run and a replay both build their state through this function, so
 * what a viewer sees at a moment of a replay is what a viewer of the live run saw then.
 * An event type this version does not know changes nothing but `seq`: it still shows in the log.
 */
// biome-ignore lint/complexity/noExcessiveCognitiveComplexity: one flat case per event type, each a guard and an assignment; the score counts every case's guard.
export function reduce(state: RunState, event: RunEvent): RunState {
  const next: RunState = {
    ...state,
    seq: event.seq,
    phase: state.phase === "waiting" ? "running" : state.phase,
  };
  const exp = event.experiment_id;
  switch (event.type) {
    case "experiment": {
      if (exp === undefined) break;
      const was = state.experiments[exp] ?? NEW_EXPERIMENT;
      // Only the event that ends a job carries gpu_seconds, and it carries that job's total.
      const ended = event.gpu_seconds !== undefined;
      next.experiments = {
        ...state.experiments,
        [exp]: {
          status: event.status ?? was.status,
          gpuSeconds: was.gpuSeconds + (event.gpu_seconds ?? 0),
          gpuLive: ended ? 0 : was.gpuLive,
        },
      };
      break;
    }
    case "heartbeat": {
      if (exp === undefined || event.gpu_seconds === undefined) break;
      const was = state.experiments[exp] ?? NEW_EXPERIMENT;
      next.experiments = { ...state.experiments, [exp]: { ...was, gpuLive: event.gpu_seconds } };
      break;
    }
    case "metric": {
      if (exp === undefined || event.name === undefined || event.value === undefined) break;
      next.metrics = { ...state.metrics, [`${exp}:${event.name}`]: event.value };
      break;
    }
    case "text":
    case "tool": {
      if (event.source !== "agent" || event.track === null) break;
      next.activity = {
        ...state.activity,
        [event.track]: {
          ts: event.ts,
          type: event.type,
          name: event.name ?? null,
          message: event.message,
        },
      };
      break;
    }
    case "finished":
      if (state.phase !== "done") next.phase = "finished";
      break;
    case "done":
      next.phase = "done";
      break;
  }
  return next;
}
