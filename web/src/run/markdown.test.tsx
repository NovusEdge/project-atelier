import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Markdown } from "./markdown";

const render = (text: string, known: string[] = []) =>
  renderToStaticMarkup(<Markdown text={text} known={new Map(known.map((id) => [id, id]))} />);

describe("markdown from a bundle", () => {
  it("shows an image as its alt text and loads nothing", () => {
    const html = render(
      "![a pixel](https://tracker.example/p.gif) ![local](/runs/2026-12-03-other-run/bundle.json)",
    );
    expect(html).not.toContain("<img");
    expect(html).not.toContain("tracker.example");
    expect(html).toContain("a pixel");
  });

  it("follows a link only when it is http or https", () => {
    expect(render("[paper](https://example.org/x)")).toContain('href="https://example.org/x"');
    for (const target of [
      "mailto:a@example.org",
      "//evil.example/x",
      "javascript:alert(1)",
      "data:text/html,x",
      "/runs/index.json",
    ]) {
      const html = render(`[label](${target})`);
      expect(html).not.toContain("<a");
      expect(html).toContain("label");
    }
  });

  it("keeps a citation of something the bundle holds as a link on the page", () => {
    expect(render("Shown in [S1].", ["S1"])).toContain('href="#cite-S1"');
  });
});
