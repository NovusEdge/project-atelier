import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ReactMarkdown from "react-markdown";
import { describe, expect, it } from "vitest";
import { FIXTURE_IDS, fixture } from "../testing/fixtures";
import { citable, citeAnchor, remarkCites } from "./cites";

const known = new Map([
  ["S1", "S1"],
  ["S3", "S3"],
  ["E1:exact_match_r8", "0.862"],
]);

describe("remarkCites", () => {
  const render = (md: string) =>
    renderToStaticMarkup(createElement(ReactMarkdown, { remarkPlugins: [remarkCites(known)] }, md));

  it("links a citation in prose and leaves everything else alone", () => {
    const html = render(
      [
        "Better than base at [E1:exact_match_r8], as in [S1] and [S9].",
        "",
        "`inline [S1]`",
        "",
        "```",
        "echo [S1]",
        "```",
        "",
        "~~~",
        "echo [S3]",
        "~~~",
        "",
        "    indented [S1]",
        "",
        "[see [S1]](https://x.org) <https://x.org/[S3]>",
      ].join("\n"),
    );
    expect(html).toContain('<a href="#cite-E1:exact_match_r8">0.862</a>');
    expect(html).toContain('<a href="#cite-S1">S1</a> and [S9]');
    expect(html.match(/href="#cite-/g)).toHaveLength(2);
    expect(html).toContain("<code>inline [S1]</code>");
    expect(html).toContain("echo [S1]");
    expect(html).toContain("echo [S3]");
    expect(html).toContain("indented [S1]");
    expect(html).toContain('<a href="https://x.org">see [S1]</a>');
    expect(html).toContain('href="https://x.org/%5BS3%5D"');
  });

  it("uses the id of the element the run page gives each source and metric", () => {
    expect(citeAnchor("E1:exact_match_r8")).toBe("cite-E1:exact_match_r8");
  });
});

describe("citable", () => {
  it("covers every citation in every fixture report", () => {
    const unknown: string[] = [];
    for (const id of FIXTURE_IDS) {
      const { bundle } = fixture(id);
      const ids = citable(bundle, String);
      const texts = [bundle.report_md, ...bundle.verdicts.map((v) => v.evidence)];
      for (const text of texts) {
        for (const [, cited] of text.matchAll(/\[(S\d+|[A-Za-z0-9_]+:[A-Za-z0-9_.-]+)\]/g)) {
          if (!ids.has(cited)) unknown.push(`${id}: ${cited}`);
        }
      }
    }
    expect(unknown).toEqual([]);
  });

  it("shows each metric through the formatter it is given", () => {
    const { bundle } = fixture(FIXTURE_IDS.find((id) => id.endsWith("-example-test")) ?? "");
    const shown = citable(bundle, (value) => `<${value}>`);
    expect(shown.get("E1:success_rate_seed1")).toBe("<0.99996>");
    expect(shown.get("S1")).toBe("S1");
  });
});
