import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import { tanstackRouter } from "@tanstack/router-plugin/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { servedDir } from "./served-dir.ts";

const FIXTURES = fileURLToPath(new URL("../fixtures", import.meta.url));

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
        : servedDir(process.env.ATELIER_RUNS_DIR, FIXTURES),
  test: {
    environment: "node",
    include: ["src/**/*.test.{ts,tsx}"],
  },
}));
