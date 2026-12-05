import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { servedDir } from "../../served-dir";

const FIXTURES = "/repo/fixtures";

const made: string[] = [];

afterEach(() => {
  for (const dir of made.splice(0)) rmSync(dir, { recursive: true, force: true });
});

function folderWithRuns(): string {
  const dir = mkdtempSync(join(tmpdir(), "atelier-runs-"));
  made.push(dir);
  mkdirSync(join(dir, "runs"));
  writeFileSync(join(dir, "runs", "index.json"), '{"schema_version": 1, "runs": []}');
  return dir;
}

describe("servedDir", () => {
  it("is the fixtures folder when no other is named", () => {
    expect(servedDir(undefined, FIXTURES)).toBe(FIXTURES);
    expect(servedDir("", FIXTURES)).toBe(FIXTURES);
  });

  it("is the named folder when it holds runs/index.json", () => {
    const dir = folderWithRuns();
    expect(servedDir(dir, FIXTURES)).toBe(dir);
    expect(servedDir(`${dir}/`, FIXTURES)).toBe(dir);
  });

  it("refuses the runs folder itself and a folder that does not exist, and says what it needs", () => {
    const dir = folderWithRuns();
    expect(() => servedDir(join(dir, "runs"), FIXTURES)).toThrow("holds no runs/index.json");
    expect(() => servedDir(join(dir, "missing"), FIXTURES)).toThrow(
      "the folder that contains runs/",
    );
  });
});
