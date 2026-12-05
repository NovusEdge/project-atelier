import { describe, expect, it } from "vitest";
import { initialState, type RunState, reduce } from "./reduce";
import type { RunEvent } from "./types";

function ev(seq: number, over: Partial<RunEvent>): RunEvent {
  return {
    schema_version: 1,
    seq,
    ts: `2026-12-04T10:00:${String(seq).padStart(2, "0")}Z`,
    track: "T1",
    source: "run",
    type: "step",
    message: "",
    ...over,
  };
}

function play(...events: RunEvent[]): RunState {
  return events.reduce(reduce, initialState);
}

describe("reduce", () => {
  it("starts waiting and is running from the first event", () => {
    expect(initialState.phase).toBe("waiting");
    const state = play(ev(1, { type: "step" }));
    expect(state.phase).toBe("running");
    expect(state.seq).toBe(1);
  });

  it("follows an experiment's status and adds up the GPU seconds of its jobs", () => {
    const state = play(
      ev(1, { type: "experiment", experiment_id: "E1", status: "running" }),
      ev(2, { type: "experiment", experiment_id: "E1", status: "done", gpu_seconds: 10 }),
      ev(3, { type: "experiment", experiment_id: "E1", status: "running" }),
      ev(4, { type: "experiment", experiment_id: "E1", status: "failed", gpu_seconds: 5.5 }),
    );
    expect(state.experiments.E1).toEqual({ status: "failed", gpuSeconds: 15.5, gpuLive: 0 });
  });

  it("shows a running job's GPU seconds from its heartbeats, then replaces them with its total", () => {
    const running = play(
      ev(1, { type: "experiment", experiment_id: "E1", status: "running" }),
      ev(2, { type: "heartbeat", experiment_id: "E1", gpu_seconds: 30 }),
      ev(3, { type: "heartbeat", experiment_id: "E1", gpu_seconds: 60 }),
    );
    expect(running.experiments.E1).toEqual({ status: "running", gpuSeconds: 0, gpuLive: 60 });
    const ended = reduce(
      running,
      ev(4, { type: "experiment", experiment_id: "E1", status: "done", gpu_seconds: 71.2 }),
    );
    expect(ended.experiments.E1).toEqual({ status: "done", gpuSeconds: 71.2, gpuLive: 0 });
  });

  it("treats a heartbeat for an experiment it has not seen as that experiment running", () => {
    const state = play(ev(1, { type: "heartbeat", experiment_id: "E2", gpu_seconds: 30 }));
    expect(state.experiments.E2).toEqual({ status: "running", gpuSeconds: 0, gpuLive: 30 });
  });

  it("keeps the latest value of each metric under the bundle's metric id", () => {
    const state = play(
      ev(1, { type: "metric", experiment_id: "E1", name: "accuracy", value: 0.5 }),
      ev(2, { type: "metric", experiment_id: "E1", name: "accuracy", value: 0.75 }),
      ev(3, { type: "metric", experiment_id: "E2", name: "accuracy", value: 0.25 }),
    );
    expect(state.metrics).toEqual({ "E1:accuracy": 0.75, "E2:accuracy": 0.25 });
  });

  it("remembers the last thing each track's agent said or did", () => {
    const state = play(
      ev(1, { source: "agent", type: "text", track: "T1", message: "Reading the plan." }),
      ev(2, { source: "agent", type: "tool", track: "T2", name: "Bash", message: "ls" }),
      ev(3, { source: "agent", type: "tool", track: "T1", name: "Read", message: "plan.json" }),
      ev(4, { source: "run", type: "step", track: "T1", message: "J1 exited 0" }),
    );
    expect(state.activity.T1).toEqual({
      ts: "2026-12-04T10:00:03Z",
      type: "tool",
      name: "Read",
      message: "plan.json",
    });
    expect(state.activity.T2.name).toBe("Bash");
  });

  it("moves to finished when the checks pass and to done when the agent exits", () => {
    expect(play(ev(1, { type: "finished" })).phase).toBe("finished");
    expect(play(ev(1, { type: "finished" }), ev(2, { type: "done" })).phase).toBe("done");
  });

  it("stays done when a late finished event follows", () => {
    expect(play(ev(1, { type: "done" }), ev(2, { type: "finished" })).phase).toBe("done");
  });

  it("changes only the sequence number for an event type it does not know", () => {
    const before = play(ev(1, { type: "experiment", experiment_id: "E1", status: "running" }));
    const after = reduce(before, ev(2, { type: "lead_spawned_vm", source: "lead" }));
    expect(after).toEqual({ ...before, seq: 2 });
    expect(after.experiments).toBe(before.experiments);
  });

  it("never changes the state it was given", () => {
    const frozen = Object.freeze({ ...initialState, experiments: Object.freeze({}) });
    expect(() =>
      reduce(frozen, ev(1, { type: "experiment", experiment_id: "E1", status: "running" })),
    ).not.toThrow();
    expect(frozen.experiments).toEqual({});
  });
});
