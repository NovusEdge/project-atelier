import type { Bundle, Verdict } from "../bundle/types";
import { count, NOT_RECORDED, seconds } from "./format";
import { Markdown } from "./markdown";

type Props = {
  hypotheses: { id: string; text: string }[];
  verdicts: Verdict[];
  report: string;
  nextDirections: string[];
  known: ReadonlyMap<string, string>;
};

export function FindingsSection({ hypotheses, verdicts, report, nextDirections, known }: Props) {
  const hypothesis = new Map(hypotheses.map((h) => [h.id, h.text]));
  return (
    <section data-section="findings" className="grid grid-cols-1 gap-10">
      <div data-section="verdicts" className="grid grid-cols-1 gap-6">
        <h2 className="text-3xl">Verdicts</h2>
        {verdicts.length === 0 && <p className="text-ink-3">This run gave no verdicts.</p>}
        <ul className="grid grid-cols-1 gap-8">
          {verdicts.map((verdict) => (
            <li key={verdict.hypothesis_id} className="grid grid-cols-1 gap-3">
              <p>
                <span className="chip on mr-3">{verdict.verdict}</span>
                <span className="label text-ink-3">
                  {verdict.hypothesis_id} ·{" "}
                  {verdict.computed ? "computed from the pass rules" : "the agent's reading"}
                </span>
              </p>
              <p className="max-w-[72ch] text-ink-2">{hypothesis.get(verdict.hypothesis_id)}</p>
              <Markdown text={verdict.evidence} known={known} />
              {verdict.agent_note && <Markdown text={verdict.agent_note} known={known} />}
            </li>
          ))}
        </ul>
      </div>

      <div data-section="report" className="grid grid-cols-1 gap-6">
        <h2 className="text-3xl">Report</h2>
        {report ? (
          <Markdown text={report} known={known} />
        ) : (
          <p className="text-ink-3">This run wrote no report.</p>
        )}
      </div>

      {nextDirections.length > 0 && (
        <div data-section="next" className="grid grid-cols-1 gap-6">
          <h2 className="text-3xl">What to try next</h2>
          <ul className="grid grid-cols-1 gap-0">
            {nextDirections.map((direction) => (
              <li key={direction} className="row">
                <span>{direction}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

export function UsageSection({ bundle }: { bundle: Bundle }) {
  const { usage, models } = bundle;
  const facts: [string, string][] = [
    ["GPU time", seconds(usage.gpu_seconds)],
    ["Wall time", seconds(usage.wall_seconds)],
    ["Web calls", count(usage.web_calls)],
    ["Tokens in", count(usage.tokens_in)],
    ["Tokens out", count(usage.tokens_out)],
    ["Lead model", models.lead ?? NOT_RECORDED],
    ["Agent models", models.agents.length > 0 ? models.agents.join(", ") : NOT_RECORDED],
    ["Harness", bundle.harness_version],
  ];
  return (
    <section data-section="usage" className="grid grid-cols-1 gap-6">
      <h2 className="text-3xl">What it used</h2>
      <dl className="flex flex-wrap gap-x-10 gap-y-3">
        {facts.map(([name, value]) => (
          <div key={name}>
            <dt className="label text-ink-3">{name}</dt>
            <dd className="tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
