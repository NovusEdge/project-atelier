import { describe, expect, it } from "vitest";
import { FIXTURE_IDS, fixture, fixtureEnding } from "../testing/fixtures";
import { initialState, reduce } from "./reduce";
import { ms, timeline, viewAt } from "./timeline";
import type { Bundle, RunEvent } from "./types";

describe("ms", () => {
  it("reads a time with microseconds to the millisecond", () => {
    expect(ms("2026-12-03T15:59:07.161674Z")).toBe(Date.UTC(2026, 11, 3, 15, 59, 7, 161));
  });

  it("reads a time with no fraction and one with an offset", () => {
    expect(ms("2026-12-03T15:59:07Z")).toBe(Date.UTC(2026, 11, 3, 15, 59, 7));
    expect(ms("2026-12-03T17:59:07+02:00")).toBe(Date.UTC(2026, 11, 3, 15, 59, 7));
  });
});

describe.each(FIXTURE_IDS)("fixture %s", (id) => {
  const { bundle, events } = fixture(id);
  const tl = timeline(bundle, events);

  it("has a timeline that holds every event and every job", () => {
    expect(tl.start).toBeLessThanOrEqual(tl.eventMs[0]);
    expect(tl.end).toBeGreaterThanOrEqual(tl.eventMs.at(-1) as number);
    for (const job of bundle.jobs) {
      if (job.started_at) expect(ms(job.started_at)).toBeGreaterThanOrEqual(tl.start);
      if (job.ended_at) expect(ms(job.ended_at)).toBeLessThanOrEqual(tl.end);
    }
  });

  it("shows nothing before the run starts", () => {
    const view = viewAt(bundle, events, tl, tl.start - 1);
    expect(view.atEnd).toBe(false);
    expect(view.shown).toEqual([]);
    expect(view.state).toEqual(initialState);
    expect(view.jobs).toEqual([]);
    expect(view.metrics).toEqual([]);
    expect(view.media).toEqual([]);
    expect(view.experiments.every((e) => e.status === "pending" && e.gpuSeconds === 0)).toBe(true);
  });

  it("shows the bundle's final record at the end", () => {
    const view = viewAt(bundle, events, tl, tl.end);
    expect(view.atEnd).toBe(true);
    expect(view.shown).toHaveLength(events.length);
    expect(view.state.phase).toBe("done");
    expect(view.metrics).toBe(bundle.metrics);
    expect(view.media).toEqual(bundle.media);
    expect(view.jobs.map((j) => j.id)).toEqual(bundle.jobs.map((j) => j.id));
    expect(view.jobs.every((j) => j.state === "exited")).toBe(true);
    for (const record of bundle.experiments) {
      const shown = view.experiments.find((e) => e.id === record.id);
      expect(shown?.status).toBe(record.status);
      expect(shown?.gpuSeconds).toBe(record.gpu_seconds);
    }
  });

  it("lists every planned experiment, started or not", () => {
    const view = viewAt(bundle, events, tl, tl.start);
    expect(view.experiments.map((e) => e.id)).toEqual(
      expect.arrayContaining(bundle.plan.experiments.map((e) => e.id)),
    );
  });
});

describe("viewAt in the middle of a run", () => {
  const { bundle, events } = fixtureEnding("-example-explore");
  const tl = timeline(bundle, events);

  it("shows a job as running between its start and its end", () => {
    const job = bundle.jobs.find((j) => j.started_at && j.ended_at);
    if (!job?.started_at || !job.ended_at) throw new Error("fixture has no timed job");
    const during = viewAt(bundle, events, tl, ms(job.started_at));
    expect(during.jobs.find((j) => j.id === job.id)?.state).toBe("running");
    const before = viewAt(bundle, events, tl, ms(job.started_at) - 1);
    expect(before.jobs.find((j) => j.id === job.id)).toBeUndefined();
    const after = viewAt(bundle, events, tl, ms(job.ended_at));
    expect(after.jobs.find((j) => j.id === job.id)?.state).toBe("exited");
  });

  it("shows a video only once the job that made it has ended", () => {
    const media = bundle.media.find((m) => m.job_id !== null);
    const job = bundle.jobs.find((j) => j.id === media?.job_id);
    if (!media || !job?.ended_at) throw new Error("fixture has no video with a job");
    const before = viewAt(bundle, events, tl, ms(job.ended_at) - 1);
    expect(before.media).not.toContainEqual(media);
    const after = viewAt(bundle, events, tl, ms(job.ended_at));
    expect(after.media).toContainEqual(media);
  });

  it("shows a metric from its first event on, with the job the record names for it", () => {
    const first = events.find((e) => e.type === "metric");
    if (!first) throw new Error("fixture has no metric event");
    expect(viewAt(bundle, events, tl, ms(first.ts) - 1).metrics).toEqual([]);
    // Several metrics can share one millisecond, so the view may hold more than this one.
    const id = `${first.experiment_id}:${first.name}`;
    const shown = viewAt(bundle, events, tl, ms(first.ts)).metrics.find((m) => m.id === id);
    expect(shown?.value).toBe(first.value);
    expect(shown?.job_id).toBe(bundle.metrics.find((m) => m.id === id)?.job_id);
  });
});

/** Where a bundle's final record and the state its events build differ. Empty when they agree. */
function disagreements(bundle: Bundle, events: RunEvent[]): string[] {
  const state = events.reduce(reduce, initialState);
  const out: string[] = [];
  for (const m of bundle.metrics) {
    if (state.metrics[m.id] !== m.value) {
      out.push(`${m.id}: record ${m.value}, events ${state.metrics[m.id]}`);
    }
  }
  for (const id of Object.keys(state.metrics)) {
    if (!bundle.metrics.some((m) => m.id === id)) out.push(`${id}: in the events only`);
  }
  for (const record of bundle.experiments) {
    const live = state.experiments[record.id];
    if (live?.status !== record.status) {
      out.push(`${record.id} status: record ${record.status}, events ${live?.status ?? "none"}`);
    }
    const seconds = live?.gpuSeconds ?? 0;
    if (Math.abs(seconds - record.gpu_seconds) > 0.05) {
      out.push(
        `${record.id} gpu_seconds: record ${record.gpu_seconds}, events ${seconds.toFixed(1)}`,
      );
    }
  }
  return out;
}

describe("the events of a run rebuild its final record", () => {
  // No run gets an exception here. A record that disagrees with its events is a fault in
  // whatever wrote the bundle.
  it.each(FIXTURE_IDS)("%s", (id) => {
    const { bundle, events } = fixture(id);
    expect(disagreements(bundle, events)).toEqual([]);
  });
});
