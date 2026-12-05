// Fails when the build output holds something that must not ship.
//   agentation: a development tool under the PolyForm Shield licence, which this project does not ship.
//   runs/: a build carries no bundles. The fixtures are example runs, and published runs are copied in at launch.
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const dist = new URL("../dist/", import.meta.url).pathname;
const problems = [];

if (!existsSync(dist)) problems.push("dist/ does not exist: run the build first");
if (existsSync(join(dist, "runs")))
  problems.push("dist/runs exists: a build must carry no bundles");

for (const entry of existsSync(dist) ? readdirSync(dist, { recursive: true }) : []) {
  if (!/\.(js|css|html|map)$/.test(entry)) continue;
  if (/agentation/i.test(entry) || /agentation/i.test(readFileSync(join(dist, entry), "utf8"))) {
    problems.push(`${entry} contains agentation`);
  }
}

for (const problem of problems) console.error(`check-dist: ${problem}`);
process.exit(problems.length > 0 ? 1 : 0);
