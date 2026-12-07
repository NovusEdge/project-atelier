import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import { tanstackRouter } from "@tanstack/router-plugin/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { servedDir } from "./served-dir.ts";

const FIXTURES = fileURLToPath(new URL("../fixtures", import.meta.url));

// ATELIER_APPVIEW points the dev server at a running registry instead of a folder of runs, and
// everything the registry answers is passed through to it.
const APPVIEW = process.env.ATELIER_APPVIEW;
const REGISTRY_PATHS = ["/runs", "/api", "/xrpc", "/oauth-client-metadata.json"];

// The node's own API (`just api`), for the projects and sessions screens; behind Caddy it shares
// the app's origin. Vite takes the first path that matches, so these come before the registry's
// "/api". A node's run id is 12 hex digits, which a registry's /api/runs/<did>/<rkey> never is.
const NODE = process.env.ATELIER_NODE ?? "http://127.0.0.1:8000";
const NODE_PATHS = [
  "/api/projects",
  "/api/sessions",
  "/api/models",
  "^/api/runs/[0-9a-f]{12}(/|$)",
];

function proxy(mode: string) {
  if (mode === "test") return undefined;
  const node = NODE_PATHS.map((path) => [path, NODE]);
  const registry = APPVIEW ? REGISTRY_PATHS.map((path) => [path, APPVIEW]) : [];
  return Object.fromEntries([...node, ...registry]);
}

export default defineConfig(({ command, mode }) => ({
  plugins: [
    // Before react(): it writes src/routeTree.gen.ts, which the app imports.
    tanstackRouter({ target: "react", autoCodeSplitting: true }),
    react(),
    tailwindcss(),
  ],
  // The dev server serves one folder at the site root: fixtures/, or the folder ATELIER_RUNS_DIR
  // names (served-dir.ts). The test runner always gets fixtures/, so a variable left in the shell
  // cannot change or stop the suite. A build ships no bundles: runs are published by copying
  // them in at launch, and a private folder of runs must never end up in dist/.
  publicDir:
    command === "build"
      ? false
      : mode === "test"
        ? FIXTURES
        : APPVIEW
          ? false
          : servedDir(process.env.ATELIER_RUNS_DIR, FIXTURES),
  server: {
    // A loopback OAuth client must be opened at 127.0.0.1, and localhost can resolve to ::1 alone.
    host: "127.0.0.1",
    proxy: proxy(mode),
  },
  test: {
    environment: "node",
    include: ["src/**/*.test.{ts,tsx}"],
  },
}));
