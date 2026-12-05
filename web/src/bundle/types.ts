import type { AtelierRunBundleVersion1, AtelierRunEventVersion1 } from "./schema.gen";

export type {
  Experiment,
  Job,
  Media,
  Metric,
  Plan,
  Source,
  Track,
  Usage,
  Verdict,
} from "./schema.gen";

export type Bundle = AtelierRunBundleVersion1;
export type RunEvent = AtelierRunEventVersion1;

/** One row of index.json, as bundle/index.py writes it. */
export type RunSummary = {
  id: string;
  question: string;
  kind: Bundle["kind"];
  origin: Bundle["origin"];
  status: Bundle["status"];
  created_at: string;
  verdicts: Record<"supported" | "refuted" | "inconclusive", number>;
  experiments: number;
  has_video: boolean;
};

export type RunIndex = { schema_version: 1; runs: RunSummary[] };
