import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { timeline, viewAt } from "../bundle/timeline";
import type { Bundle, RunEvent } from "../bundle/types";
import { FIXTURE_IDS, fixture, fixtureEnding } from "../testing/fixtures";
import { RunPage } from "./run-page";
import type { Replay } from "./use-replay";

type Moment = (start: number, end: number) => number;

const atEnd: Moment = (_start, end) => end;

function render(bundle: Bundle, events: RunEvent[], at: Moment): string {
  const tl = timeline(bundle, events);
  const t = at(tl.start, tl.end);
  const replay: Replay = {
    t,
    playing: false,
    speed: 10,
    toggle() {},
    seek() {},
    setSpeed() {},
  };
  return renderToStaticMarkup(
    <RunPage
      runKey={bundle.id}
      bundle={bundle}
      tl={tl}
      view={viewAt(bundle, events, tl, t)}
      replay={replay}
      network={null}
    />,
  );
}

function page(id: string, at: Moment): string {
  const { bundle, events } = fixture(id);
  return render(bundle, events, at);
}

describe.each(FIXTURE_IDS)("run page for %s", (id) => {
  it("renders at the start, in the middle and at the end", () => {
    const moments: Moment[] = [(start) => start, (start, end) => (start + end) / 2, atEnd];
    for (const at of moments) {
      const html = page(id, at);
      expect(html).toContain('data-section="replay"');
      expect(html).toContain('data-section="plan"');
      expect(html).not.toContain("undefined");
      expect(html).not.toContain("NaN");
    }
  });

  it("holds back the verdicts and the report until the end", () => {
    expect(page(id, (start) => start)).not.toContain('data-section="report"');
    expect(page(id, atEnd)).toContain('data-section="report"');
  });

  it("lets the scrubber reach the end of the run", () => {
    const { bundle, events } = fixture(id);
    const tl = timeline(bundle, events);
    const scrub = page(id, atEnd).match(/<input type="range"[^>]*>/)?.[0] ?? "";
    const attr = (name: string) => scrub.match(new RegExp(` ${name}="([^"]+)"`))?.[1];
    const [min, max, step] = [Number(attr("min")), Number(attr("max")), Number(attr("step"))];
    // Unless its step is "any", a range input snaps to its min plus a whole number of steps. The
    // end must be exactly such a value: one short of it never shows the record, and one past it
    // is clamped to the end, snapped by the browser and handed back as a change to before the end.
    const highest = attr("step") === "any" ? max : min + Math.floor((max - min) / step) * step;
    expect(highest).toBe(tl.end);
  });

  it("says that the run is an example", () => {
    expect(page(id, atEnd)).toContain("an example run");
  });
});

describe("run page", () => {
  it("links each citation in the report to an element that exists on the page", () => {
    const { bundle } = fixtureEnding("-example-explore");
    const html = page(bundle.id, atEnd);
    const targets = [...html.matchAll(/href="#(cite-[^"]+)"/g)].map((m) => m[1]);
    expect(targets.length).toBeGreaterThan(0);
    for (const target of targets) expect(html).toContain(`id="${target}"`);
  });

  it("says a field was not recorded when the run did not record it", () => {
    const { bundle } = fixtureEnding("-example-failed");
    expect(bundle.usage.tokens_in).toBeNull();
    expect(page(bundle.id, atEnd)).toContain("not recorded");
  });

  it("shows the web calls of a run whose jobs are all web calls", () => {
    const { bundle } = fixtureEnding("-example-web-only");
    expect(bundle.jobs.every((job) => job.kind === "web")).toBe(true);
    expect(page(bundle.id, atEnd)).toContain("3 web calls");
  });

  it("does not call an experiment running once the run is over", () => {
    // No example run ends with an experiment left open, so the record is changed for this test.
    const { bundle, events } = fixtureEnding("-example-explore");
    const open = bundle.experiments.map((e) => ({ ...e, status: "running" }));
    const html = render({ ...bundle, experiments: open }, events, atEnd);
    expect(html).toContain("never closed");
    expect(html).not.toContain(">running<");
  });

  it("does not call a planned experiment pending once the run is over", () => {
    const { bundle } = fixtureEnding("-example-web-only");
    expect(bundle.plan.experiments.length).toBeGreaterThan(0);
    expect(bundle.experiments).toEqual([]);
    const html = page(bundle.id, atEnd);
    expect(html).not.toContain(">pending<");
    expect(html).toContain(">not run<");
    expect(html).not.toContain("GPU 0 s");
  });

  it("shows the pass rules of a test run and that its verdicts were computed", () => {
    const { bundle } = fixtureEnding("-example-test");
    const html = page(bundle.id, atEnd);
    expect(html).toContain("H1: success_rate in E1, higher is better, against untuned");
    expect(html).toContain(
      "3 seeds · supported at a mean gain of 1 or more, every seed improving; refuted at 0.5 or less",
    );
    expect(html).toContain("Rules frozen at approval, sha256");
    // Every verdict carries the label, so none is passed off as the agent's own reading.
    expect(html.match(/computed from the pass rules/g)).toHaveLength(bundle.verdicts.length);
  });

  it("shows a metric token in a report as the value the run recorded", () => {
    const { bundle } = fixtureEnding("-example-test");
    const html = page(bundle.id, atEnd);
    expect(html).toContain('<a href="#cite-E1:success_rate_seed1">0.99996</a>');
    expect(html).not.toContain(">E1:success_rate_seed1</a>");
  });

  it("does not show a metric just under its threshold as having reached it", () => {
    const { bundle } = fixtureEnding("-example-test");
    expect(bundle.metrics.find((m) => m.id === "E1:success_rate_seed1")?.value).toBe(0.99996);
    const row =
      page(bundle.id, atEnd).match(/id="cite-E1:success_rate_seed1".*?<\/div>/)?.[0] ?? "";
    expect(row).toContain(">0.99996<");
    expect(row).not.toContain(">1<");
  });

  it("shows why a failed run failed, its failed jobs and that it wrote no report", () => {
    const { bundle } = fixtureEnding("-example-failed");
    const html = page(bundle.id, atEnd);
    expect(html).toContain("Failed at run (harness): stopped after 2 identical failures of E1");
    expect(html).toContain(">exit 1<");
    expect(html).toContain("This run wrote no report.");
    expect(html).toContain("This run gave no verdicts.");
  });
});
