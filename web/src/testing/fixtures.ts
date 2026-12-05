import { readdirSync, readFileSync } from "node:fs";
import { parseBundle, parseEvents } from "../bundle/load";

const RUNS = new URL("../../../fixtures/runs/", import.meta.url);

/** Every fixture run, in name order. They are the example runs that bundle/examples.py writes. */
export const FIXTURE_IDS = readdirSync(RUNS, { withFileTypes: true })
  .filter((entry) => entry.isDirectory())
  .map((entry) => entry.name)
  .sort();

export function fixture(id: string) {
  const read = (name: string) => readFileSync(new URL(`${id}/${name}`, RUNS), "utf8");
  return { bundle: parseBundle(read("bundle.json")), events: parseEvents(read("events.jsonl")) };
}

/** The fixture whose id ends with `tail`, for tests that need one particular run. */
export function fixtureEnding(tail: string) {
  const id = FIXTURE_IDS.find((name) => name.endsWith(tail));
  if (!id) throw new Error(`no fixture run ends with ${tail}`);
  return fixture(id);
}
