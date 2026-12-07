import { findAndReplace } from "mdast-util-find-and-replace";
import type { Bundle } from "./types";

const CITE = /\[(S\d+|[A-Za-z0-9_]+:[A-Za-z0-9_.-]+)\](?![([])/g;

/** The element id a citation links to. Sources and metrics on the run page carry it. */
export function citeAnchor(id: string): string {
  return `cite-${id}`;
}

/**
 * Everything a report may cite, with what the page shows in its place: a source keeps its id,
 * and a metric shows its recorded value. A report states a result as its token, so the number a
 * reader sees is the one the run recorded and not one an agent typed.
 */
export function citable(bundle: Bundle, show: (value: number) => string): Map<string, string> {
  return new Map([
    ...bundle.sources.map((s): [string, string] => [s.id, s.id]),
    ...bundle.metrics.map((m): [string, string] => [m.id, show(m.value)]),
  ]);
}

/**
 * A remark plugin that turns `[S1]` and `[E1:accuracy]` in a report into links to that source or
 * metric on the page. Only prose text nodes are rewritten: code, inline code and autolinks are
 * other node types, and link text is skipped. A citation of something the bundle does not hold
 * stays plain text.
 */
export function remarkCites(known: ReadonlyMap<string, string>) {
  return () => (tree: Parameters<typeof findAndReplace>[0]) => {
    findAndReplace(
      tree,
      [
        CITE,
        (_whole: string, id: string) => {
          const shown = known.get(id);
          if (shown === undefined) return false;
          return {
            type: "link",
            url: `#${citeAnchor(id)}`,
            children: [{ type: "text", value: shown }],
          };
        },
      ],
      { ignore: ["link", "linkReference"] },
    );
  };
}
