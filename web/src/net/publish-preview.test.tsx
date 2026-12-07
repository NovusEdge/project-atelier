import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { PREVIEW } from "../testing/net";
import { isChosen, PublishPreview } from "./publish-preview";

describe("PublishPreview", () => {
  it("lists what the node left out", () => {
    const left = ["code/E1/.cache/x.py: a bundle cannot hold a file at this path"];
    const html = renderToStaticMarkup(
      <PublishPreview
        preview={{ ...PREVIEW, left_out: left }}
        limit={null}
        onLicense={() => {}}
        busy={false}
      />,
    );
    expect(html).toContain('data-section="left-out"');
    expect(html).toContain(left[0]);
    const none = renderToStaticMarkup(
      <PublishPreview preview={PREVIEW} limit={null} onLicense={() => {}} busy={false} />,
    );
    expect(none).not.toContain('data-section="left-out"');
  });

  it("offers the licences with none chosen, and states the withdrawal rule", () => {
    const html = renderToStaticMarkup(
      <PublishPreview
        preview={{ ...PREVIEW, license: null }}
        limit={null}
        onLicense={() => {}}
        busy={false}
      />,
    );
    expect(html.match(/type="radio"/g)).toHaveLength(3);
    expect(html).not.toContain("checked");
    expect(html).toContain("the stub stops naming you");
  });

  it("fixes the licence once a record is written under it, and says why", () => {
    const html = renderToStaticMarkup(
      <PublishPreview preview={PREVIEW} limit={null} onLicense={() => {}} busy={false} locked />,
    );
    expect(html).toMatch(/<fieldset[^>]*disabled/);
    expect(html).toContain("A record was already written under this licence");
  });

  it.each([
    ["an offered licence with a publication row", PREVIEW, true],
    ["no licence", { ...PREVIEW, license: null }, false],
    ["a licence that is not offered", { ...PREVIEW, license: "WTFPL" }, false],
    ["a licence but no publication row", { ...PREVIEW, node: null, created_at: null }, false],
  ])("counts %s as chosen: %s", (_name, preview, want) => {
    expect(isChosen(preview)).toBe(want);
  });

  it("names every file too large for the person's PDS", () => {
    const html = renderToStaticMarkup(
      <PublishPreview preview={PREVIEW} limit={4} onLicense={() => {}} busy={false} />,
    );
    expect(html).toContain("Too large for your PDS: bundle.json, events.jsonl");
  });
});
