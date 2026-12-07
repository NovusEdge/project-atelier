import { citeAnchor } from "../bundle/cites";
import { safeUrl } from "../bundle/load";
import type { Source } from "../bundle/types";
import { num } from "./format";

type Rule = {
  hypothesis: string;
  experiment: string;
  metric: string;
  compare_to: string;
  better: "higher" | "lower";
  seeds: number;
  supported: { mean_gain_min?: number; every_seed_improves?: boolean };
  refuted: { mean_gain_max?: number };
};

/** What PlanSection shows. A bundle's plan and the node API's plan both have it. */
export type ShownPlan = {
  intent: string;
  hypotheses: { id: string; text: string }[];
  pass_rules: Rule[];
  approved_at?: string | null;
  rules_sha256?: string | null;
  // A bundle types its limits as a map of numbers, and the API as named fields.
  limits: object;
};

function words(key: string): string {
  return key.replaceAll("_", " ");
}

/** The thresholds that decide a rule, as the gate applies them (verify/verdicts.py). */
function thresholds(rule: Rule): string {
  const { mean_gain_min, every_seed_improves } = rule.supported;
  const { mean_gain_max } = rule.refuted;
  const parts = [];
  if (typeof mean_gain_min === "number") {
    const everySeed = every_seed_improves ? ", every seed improving" : "";
    parts.push(`supported at a mean gain of ${num(mean_gain_min)} or more${everySeed}`);
  }
  if (typeof mean_gain_max === "number") parts.push(`refuted at ${num(mean_gain_max)} or less`);
  return parts.join("; ");
}

export function PlanSection({ plan, kind }: { plan: ShownPlan; kind: "explore" | "test" }) {
  return (
    <section data-section="plan" className="grid grid-cols-1 gap-6">
      <h2 className="text-3xl">Plan</h2>
      {plan.intent && <p className="max-w-[72ch] text-ink-2">{plan.intent}</p>}

      <ol className="grid grid-cols-1 gap-0">
        {plan.hypotheses.map((hypothesis) => (
          <li key={hypothesis.id} className="row">
            <span>{hypothesis.text}</span>
            <span className="chip">{hypothesis.id}</span>
          </li>
        ))}
      </ol>

      {plan.pass_rules.length === 0 ? (
        <p data-section="pass-rules" className="confirm max-w-[72ch]">
          {kind === "test"
            ? "This test run recorded no pass rules."
            : "An explore run has no pass rules. Its verdicts are the agent's reading of the results, not a computed outcome."}
        </p>
      ) : (
        <ul data-section="pass-rules" className="grid grid-cols-1 gap-0">
          {plan.pass_rules.map((rule) => (
            <li key={`${rule.hypothesis}-${rule.experiment}-${rule.metric}`} className="row">
              <span>
                {rule.hypothesis}: {rule.metric} in {rule.experiment}, {rule.better} is better,
                against {rule.compare_to}
              </span>
              <span className="label text-ink-3">
                {[`${rule.seeds} seeds`, thresholds(rule)].filter(Boolean).join(" · ")}
              </span>
            </li>
          ))}
        </ul>
      )}
      {plan.rules_sha256 && plan.approved_at && (
        <p className="label text-ink-3">
          Rules frozen at approval, sha256 {plan.rules_sha256.slice(0, 12)}
        </p>
      )}

      <dl data-section="limits" className="flex flex-wrap gap-x-10 gap-y-3">
        {Object.entries(plan.limits).map(([key, value]) => (
          <div key={key}>
            <dt className="label text-ink-3">{words(key)}</dt>
            <dd className="tabular-nums">{num(value)}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

type ShownSource = Pick<Source, "id" | "url" | "title" | "quote" | "read_depth" | "quote_verified">;

export function SourcesSection({ sources, empty }: { sources: ShownSource[]; empty: string }) {
  return (
    <section data-section="sources" className="grid grid-cols-1 gap-6">
      <h2 className="text-3xl">Sources</h2>
      {sources.length === 0 && <p className="text-ink-3">{empty}</p>}
      <ul className="grid grid-cols-1 gap-0">
        {sources.map((source) => {
          const url = safeUrl(source.url);
          return (
            <li key={source.id} id={citeAnchor(source.id)} className="row">
              <div className="grid grid-cols-1 gap-2">
                <p>
                  {url ? (
                    <a href={url} target="_blank" rel="noreferrer" className="underline">
                      {source.title}
                    </a>
                  ) : (
                    source.title
                  )}
                </p>
                {source.quote && (
                  <blockquote className="max-w-[72ch] border-l-2 border-rule-2 pl-4 text-ink-2">
                    {source.quote}
                  </blockquote>
                )}
                <p className="label text-ink-3">
                  {source.read_depth === "full" ? "Read in full" : "Abstract only"}
                  {" · "}
                  {source.quote_verified
                    ? "quote found in the text"
                    : "quote not found in the text"}
                </p>
              </div>
              <span className="chip">{source.id}</span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
