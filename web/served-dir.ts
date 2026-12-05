import { existsSync } from "node:fs";
import { resolve } from "node:path";

/**
 * The folder the dev server serves at the site root, so that /runs/<id>/bundle.json is a run.
 * It is `fallback` unless ATELIER_RUNS_DIR names another, which must hold runs/index.json the
 * way fixtures/ does. A wrong folder stops the server: served as it is, it would show an empty
 * record page with nothing to say why.
 */
export function servedDir(chosen: string | undefined, fallback: string): string {
  if (!chosen) return fallback;
  const dir = resolve(chosen);
  if (!existsSync(resolve(dir, "runs/index.json"))) {
    throw new Error(
      `ATELIER_RUNS_DIR is ${dir}, which holds no runs/index.json. Name the folder that contains runs/, not runs/ itself.`,
    );
  }
  return dir;
}
