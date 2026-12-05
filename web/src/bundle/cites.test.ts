import { describe, expect, it } from "vitest";
import { FIXTURE_IDS, fixture } from "../testing/fixtures";
import { citable, citeAnchor, linkCites } from "./cites";

const known = new Set(["S1", "S3", "E1:exact_match_r8"]);

describe("linkCites", () => {
  it("links a source and a metric the bundle holds", () => {
    expect(linkCites("Better than base [E1:exact_match_r8], as in [S1].", known)).toBe(
      "Better than base [E1:exact_match_r8](#cite-E1:exact_match_r8), as in [S1](#cite-S1).",
    );
  });

  it("links two citations side by side", () => {
    expect(linkCites("known [S3] [S1].", known)).toBe("known [S3](#cite-S3) [S1](#cite-S1).");
  });

  it("leaves a citation of something the bundle does not hold as plain text", () => {
    expect(linkCites("see [S9] and [E7:loss]", known)).toBe("see [S9] and [E7:loss]");
  });

  it("leaves code alone", () => {
    const md = "run `ph cite [S1]` then\n```\necho [S1]\n```\nand [S1]";
    expect(linkCites(md, known)).toBe(
      "run `ph cite [S1]` then\n```\necho [S1]\n```\nand [S1](#cite-S1)",
    );
  });

  it("leaves a citation that is already a link alone", () => {
    expect(linkCites("[S1](https://example.com) and [S1][ref]", known)).toBe(
      "[S1](https://example.com) and [S1][ref]",
    );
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
      const ids = citable(bundle);
      const texts = [bundle.report_md, ...bundle.verdicts.map((v) => v.evidence)];
      for (const text of texts) {
        for (const [, cited] of text.matchAll(/\[(S\d+|[A-Za-z0-9_]+:[A-Za-z0-9_.-]+)\]/g)) {
          if (!ids.has(cited)) unknown.push(`${id}: ${cited}`);
        }
      }
    }
    expect(unknown).toEqual([]);
  });
});
