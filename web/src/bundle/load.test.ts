import { afterEach, describe, expect, it, vi } from "vitest";
import { FIXTURE_IDS, fixture } from "../testing/fixtures";
import {
  fetchIndex,
  fetchRun,
  mediaUrl,
  NotFound,
  parseBundle,
  parseEvents,
  parseIndex,
  RUN_KEY,
  safeUrl,
  statusPollMs,
  UnsupportedVersion,
} from "./load";
import type { RunStatus } from "./types";

afterEach(() => vi.unstubAllGlobals());

describe("statusPollMs", () => {
  const status = (over: Partial<RunStatus>) =>
    ({ state: "accepted", attestation: null, ...over }) as RunStatus;

  it("asks again every 5 s while the registry is still checking, and once a minute while it awaits an attestation", () => {
    expect(statusPollMs(status({ state: "queued" }))).toBe(5000);
    expect(statusPollMs(status({ attestation: "awaiting" }))).toBe(60_000);
  });

  it.each([
    ["nothing is known", undefined],
    ["a run read from a folder", null],
    ["a run that is settled", status({ attestation: "attested" })],
    ["a run that was refused", status({ state: "refused" })],
  ])("stops asking when %s", (_name, value) => {
    expect(statusPollMs(value)).toBe(false);
  });
});

describe("fetching", () => {
  const answer = (status: number, type: string, body = "") =>
    vi.stubGlobal(
      "fetch",
      async () => new Response(body, { status, headers: { "content-type": type } }),
    );

  it("reports a missing file as not found, whether the host says 404 or serves the app instead", async () => {
    answer(404, "text/plain");
    await expect(fetchIndex()).rejects.toBeInstanceOf(NotFound);
    answer(200, "text/html; charset=utf-8", "<!doctype html>");
    await expect(fetchRun("2026-12-04-a-run-ab12")).rejects.toBeInstanceOf(NotFound);
  });

  it("reports any other failure with its status", async () => {
    answer(503, "text/plain");
    await expect(fetchIndex()).rejects.toThrow("could not be loaded (HTTP 503)");
  });
});

const line = (seq: number, version = 1) =>
  JSON.stringify({
    schema_version: version,
    seq,
    ts: "2026-12-04T10:00:00Z",
    track: null,
    source: "run",
    type: "step",
    message: "",
  });

describe("parseEvents", () => {
  it("reads one event per line and skips blank lines", () => {
    expect(parseEvents(`${line(1)}\n\n${line(2)}\n`).map((e) => e.seq)).toEqual([1, 2]);
  });

  it("reads an empty file as no events", () => {
    expect(parseEvents("")).toEqual([]);
  });

  it("refuses an event of a version it does not know", () => {
    expect(() => parseEvents(`${line(1)}\n${line(2, 2)}\n`)).toThrow(UnsupportedVersion);
  });
});

describe("parseBundle and parseIndex", () => {
  it("refuse a version they do not know and say which", () => {
    expect(() => parseBundle('{"schema_version": 2}')).toThrow("format version 2");
    expect(() => parseIndex('{"runs": []}')).toThrow(UnsupportedVersion);
    expect(() => parseBundle("null")).toThrow(UnsupportedVersion);
  });

  it("read every fixture", () => {
    for (const id of FIXTURE_IDS) {
      expect(RUN_KEY.test(id)).toBe(true);
      expect(fixture(id).bundle.id).toBe(id);
    }
  });
});

describe("safeUrl", () => {
  it("keeps http and https links", () => {
    expect(safeUrl("https://arxiv.org/abs/2106.09685")).toBe("https://arxiv.org/abs/2106.09685");
    expect(safeUrl("http://example.com/a")).toBe("http://example.com/a");
  });

  it("drops every other kind of link", () => {
    expect(safeUrl("javascript:alert(1)")).toBeNull();
    expect(safeUrl("data:text/html,<script>1</script>")).toBeNull();
    expect(safeUrl("/relative")).toBeNull();
    expect(safeUrl("")).toBeNull();
    expect(safeUrl(null)).toBeNull();
  });
});

describe("mediaUrl", () => {
  const run = "2026-12-04-a-run-ab12";

  it("builds the address of a file under media/", () => {
    expect(mediaUrl(run, "media/E1-rollout.mp4")).toBe(`/runs/${run}/media/E1-rollout.mp4`);
  });

  it("refuses a path that leaves media/ and a run id that is not one", () => {
    expect(mediaUrl(run, "media/../../index.json")).toBeNull();
    expect(mediaUrl(run, "media/a/b.mp4")).toBeNull();
    expect(mediaUrl(run, "bundle.json")).toBeNull();
    expect(mediaUrl("../other", "media/E1-rollout.mp4")).toBeNull();
  });

  it("refuses the media folder itself and a file type the schema does not allow", () => {
    expect(mediaUrl(run, "media/..")).toBeNull();
    expect(mediaUrl(run, "media/.")).toBeNull();
    expect(mediaUrl(run, "media/page.html")).toBeNull();
    expect(mediaUrl(run, "media/drawing.svg")).toBeNull();
  });

  it("builds the address of a published run's media under its key", () => {
    const key = "did:plc:abc123/bafkreihdizbsainqif4vddmwctzvmdgnoe2uutxbaho4xcj5nfm2tvrqdq";
    expect(mediaUrl(key, "media/E1-rollout.mp4")).toBe(`/runs/${key}/media/E1-rollout.mp4`);
  });

  it("refuses a published key whose record key leaves the run", () => {
    expect(mediaUrl("did:plc:abc123/..", "media/E1-rollout.mp4")).toBeNull();
    expect(mediaUrl("did:plc:abc123/../x", "media/E1-rollout.mp4")).toBeNull();
    expect(mediaUrl("did:plc:abc123", "media/E1-rollout.mp4")).toBeNull();
  });

  it("accepts every media path in the fixtures", () => {
    for (const id of FIXTURE_IDS) {
      for (const m of fixture(id).bundle.media) expect(mediaUrl(id, m.path)).not.toBeNull();
    }
  });
});
