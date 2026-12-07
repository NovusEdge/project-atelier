import { citable } from "../bundle/cites";
import type { Timeline, View } from "../bundle/timeline";
import type { Bundle, RunStatus } from "../bundle/types";
import { FindingsSection, UsageSection } from "./findings";
import { num, when } from "./format";
import { NetworkSection } from "./network";
import { PlanSection, SourcesSection } from "./plan";
import {
  ExperimentsSection,
  JobsSection,
  LogSection,
  MediaSection,
  TracksSection,
} from "./progress";
import { ReplayBar } from "./replay-bar";
import type { Replay } from "./use-replay";

const ORIGIN = {
  atelier: "run on Atelier",
  hackathon: "from the NS27 hackathon",
  contributed: "contributed",
  example: "an example run",
} as const;

type Props = {
  runKey: string;
  bundle: Bundle;
  tl: Timeline;
  view: View;
  replay: Replay;
  network: RunStatus | null;
};

/**
 * One run, at the moment the replay clock is on. Every block carries data-section, the name the
 * owner points at when annotating the page. The order and the layout are settled in those rounds.
 */
export function RunPage({ runKey, bundle, tl, view, replay, network }: Props) {
  const known = citable(bundle, num);
  return (
    <article className="band">
      <div className="inner grid grid-cols-1 gap-14 pb-24 pt-28">
        <header data-section="header" className="grid grid-cols-1 gap-5">
          <p className="label text-ink-3">
            {bundle.project.name} · {bundle.kind === "test" ? "Test run" : "Explore run"} ·{" "}
            {ORIGIN[bundle.origin]} · {when(bundle.created_at)}
          </p>
          <h1 className="max-w-[28ch] text-[clamp(30px,3.6vw,52px)] leading-[1.02] tracking-[-0.04em]">
            {bundle.question}
          </h1>
          {bundle.failure && (
            <p className="err">
              Failed at {bundle.failure.stage} ({bundle.failure.service}): {bundle.failure.message}
            </p>
          )}
        </header>
        {network && <NetworkSection status={network} />}

        <ReplayBar tl={tl} view={view} replay={replay} />
        <PlanSection plan={bundle.plan} kind={bundle.kind} />
        <SourcesSection sources={bundle.sources} empty="This run read no sources." />
        <TracksSection bundle={bundle} view={view} />
        <ExperimentsSection view={view} />
        <JobsSection view={view} />
        <MediaSection runKey={runKey} view={view} />
        <LogSection tl={tl} view={view} />
        {view.atEnd ? (
          <FindingsSection
            hypotheses={bundle.plan.hypotheses}
            verdicts={bundle.verdicts}
            report={bundle.report_md}
            nextDirections={bundle.next_directions}
            known={known}
          />
        ) : (
          <p data-section="findings" className="confirm max-w-[72ch]">
            The verdicts and the report appear when the replay reaches the end of the run.
          </p>
        )}
        <UsageSection bundle={bundle} />
      </div>
    </article>
  );
}
