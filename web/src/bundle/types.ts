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
  /** The address of the run's page: its id for a folder of runs, "<did>/<rkey>" from the registry.
   * An index written before rows had a key has none, and its rows are addressed by `id`. */
  key?: string;
  license?: string | null;
  node?: string | null;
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

/** GET /api/runs/<did>/<rkey> on the registry (api/app/net/registry.py). Lineage fields are run keys. */
export type RunStatus = {
  uri: string;
  cid: string;
  key: string;
  state: "queued" | "refused" | "accepted" | "withdrawn";
  reason: string | null;
  attestation: "attested" | "awaiting" | "unattested" | null;
  attestation_uri: string | null;
  publisher: string | null;
  node: string | null;
  license: string | null;
  fork_of: string | null;
  reproduces: string | null;
  forks: string[];
  reproductions: string[];
};
