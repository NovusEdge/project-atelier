import type { Bundle } from "./types";

const CODE = /(```[\s\S]*?```|`[^`\n]*`)/;
const CITE = /\[(S\d+|[A-Za-z0-9_]+:[A-Za-z0-9_.-]+)\](?![([])/g;

/** The element id a citation links to. Sources and metrics on the run page carry it. */
export function citeAnchor(id: string): string {
  return `cite-${id}`;
}

/** Every id a report may cite: the bundle's sources and its metrics. */
export function citable(bundle: Bundle): Set<string> {
  return new Set([...bundle.sources.map((s) => s.id), ...bundle.metrics.map((m) => m.id)]);
}

/**
 * Turns `[S1]` and `[E1:accuracy]` in a report into links to that source or metric on the page.
 * Text inside code is left alone, and so is a citation of something the bundle does not hold.
 */
export function linkCites(markdown: string, known: ReadonlySet<string>): string {
  return markdown
    .split(CODE)
    .map((part, i) =>
      i % 2 === 1
        ? part
        : part.replace(CITE, (whole, id: string) =>
            known.has(id) ? `[${id}](#${citeAnchor(id)})` : whole,
          ),
    )
    .join("");
}
