import type { Preview } from "../net/node";

/** A node's preview of a two-file run with a licence chosen. */
export const PREVIEW: Preview = {
  id: "2026-12-01-example-test",
  question: "Example: does the tuned controller balance the pole in every episode?",
  kind: "test",
  origin: "example",
  status: "done",
  license: "CC-BY-4.0",
  published: null,
  problems: [],
  node: "did:plc:node",
  created_at: "2026-12-05T10:00:00.000Z",
  fork_of: null,
  reproduces: null,
  files: [
    { path: "bundle.json", bytes: 8, mime_type: "application/json" },
    { path: "events.jsonl", bytes: 8, mime_type: "text/plain" },
  ],
  total_bytes: 16,
  left_out: [],
  can_rebuild: false,
};

export const FILES: Record<string, string> = {
  "bundle.json": '{"a":1}\n',
  "events.jsonl": "atelier\n",
};
