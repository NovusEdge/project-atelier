// Fails when the record page, any run page, or, while `just api` runs, any page of the node's
// projects and sessions is wider than a 390 px screen.
//
//     node scripts/check-width.mjs [http://localhost:5173]
//
// It needs the dev server running and `chromium` on the PATH, so it is run by hand and not in CI.
// Layout is the one thing the render tests cannot see: a single unbreakable string widens a page.
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const base = process.argv[2] ?? "http://localhost:5173";
const WIDTH = 390;
// The node's owner login, from the same variables as api/.env. The page gets it only as the
// answer to a 401 challenge from the dev server's own origin, never as a header on every request.
const owner = process.env.OWNER_PASSWORD
  ? { username: process.env.OWNER_USER ?? "owner", password: process.env.OWNER_PASSWORD }
  : null;
const authorized = owner
  ? {
      headers: {
        Authorization:
          "Basic " + Buffer.from(`${owner.username}:${owner.password}`).toString("base64"),
      },
    }
  : {};
const port = 9300 + Math.floor(Math.random() * 600);
const profile = mkdtempSync(join(tmpdir(), "check-width-"));
const chromium = spawn(
  "chromium",
  [
    "--headless=new",
    "--disable-gpu",
    `--remote-debugging-port=${port}`,
    `--user-data-dir=${profile}`,
    "about:blank",
  ],
  { stdio: "ignore" },
);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function tab() {
  for (let tries = 0; tries < 50; tries++) {
    await sleep(200);
    try {
      const tabs = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      const found = tabs.find((t) => t.type === "page");
      if (found) return found.webSocketDebuggerUrl;
    } catch {
      // Chromium is not listening yet.
    }
  }
  throw new Error("chromium did not start");
}

/** The projects page, and every project and session page the node behind the dev server holds,
 * or none when no node answers. */
async function nodePages() {
  const ask = async (path) => {
    const response = await fetch(base + path, authorized);
    if (response.status === 401) {
      console.error("check-width: the node wants its login: set OWNER_PASSWORD (and OWNER_USER)");
      chromium.kill();
      process.exit(1);
    }
    const json = response.headers.get("content-type")?.includes("application/json");
    return response.ok && json ? response.json() : null;
  };
  const active = await ask("/api/projects?archived=false").catch(() => null);
  const archived = (await ask("/api/projects?archived=true").catch(() => null)) ?? [];
  const projects = active && [...active, ...archived];
  if (!projects) {
    console.log("check-width: no node answers at /api, so the projects and sessions are skipped");
    return [];
  }
  const pages = ["/projects"];
  for (const { id } of projects) {
    const project = await ask(`/api/projects/${id}`);
    pages.push(`/projects/${id}`, ...(project?.sessions ?? []).map((s) => `/sessions/${s.id}`));
  }
  return pages;
}

let failed = false;
try {
  const socket = new WebSocket(await tab());
  await new Promise((resolve) => socket.addEventListener("open", resolve));
  const waiting = new Map();
  socket.addEventListener("message", (message) => {
    const reply = JSON.parse(message.data);
    if (reply.method === "Fetch.authRequired") {
      const { requestId, authChallenge } = reply.params;
      const mine = authChallenge.origin === new URL(base).origin && owner;
      send("Fetch.continueWithAuth", {
        requestId,
        authChallengeResponse: mine
          ? { response: "ProvideCredentials", ...owner }
          : { response: "CancelAuth" },
      });
      return;
    }
    if (reply.method === "Fetch.requestPaused") {
      send("Fetch.continueRequest", { requestId: reply.params.requestId });
      return;
    }
    waiting.get(reply.id)?.(reply.result);
  });
  let sent = 0;
  const send = (method, params = {}) =>
    new Promise((resolve) => {
      waiting.set(++sent, resolve);
      socket.send(JSON.stringify({ id: sent, method, params }));
    });
  const evaluate = async (expression) =>
    (await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true })).result
      ?.value;
  const extra = () =>
    evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth");

  // Chromium raises auth challenges only for requests that match a pattern, so the dev origin's
  // requests are paused and continued at once.
  await send("Fetch.enable", {
    handleAuthRequests: true,
    patterns: [{ urlPattern: `${new URL(base).origin}/*` }],
  });
  await send("Emulation.setDeviceMetricsOverride", {
    width: WIDTH,
    height: 844,
    deviceScaleFactor: 1,
    mobile: false,
  });

  const index = await (await fetch(`${base}/runs/index.json`)).json();
  // Signed out, /publish lands on the sign-in page, which is the page a visitor sees.
  const pages = [
    "/",
    "/nodes",
    "/publish",
    ...index.runs.map((run) => `/run/${run.key ?? run.id}`),
    ...(await nodePages()),
  ];
  for (const path of pages) {
    await send("Page.navigate", { url: base + path });
    let ready = false;
    for (let tries = 0; tries < 50 && !ready; tries++) {
      await sleep(100);
      ready = await evaluate("document.querySelector('[data-section], h1') !== null");
    }
    const widths = { "as opened": ready ? await extra() : null };
    if (path.startsWith("/run/")) {
      // Play from the end starts the run over, which shows the page as it is before any result.
      await evaluate("document.querySelector('[data-section=replay] button')?.click()");
      await sleep(250);
      widths["at the start"] = await extra();
    }
    for (const [state, over] of Object.entries(widths)) {
      if (over === 0) continue;
      failed = true;
      const what = over === null ? "did not render" : `is ${over} px wider than ${WIDTH}`;
      console.error(`check-width: ${path} ${state} ${what}`);
    }
  }
  if (!failed) console.log(`check-width: ${pages.length} pages fit in ${WIDTH} px`);
  socket.close();
} finally {
  // Chromium writes to its profile until it has exited, so the folder cannot be removed before that.
  const gone = new Promise((resolve) => chromium.once("exit", resolve));
  chromium.kill();
  await gone;
  rmSync(profile, { recursive: true, force: true, maxRetries: 3 });
}
process.exit(failed ? 1 : 0);
