// Fails when the record page or any run page is wider than a 390 px screen.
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

let failed = false;
try {
  const socket = new WebSocket(await tab());
  await new Promise((resolve) => socket.addEventListener("open", resolve));
  const waiting = new Map();
  socket.addEventListener("message", (message) => {
    const reply = JSON.parse(message.data);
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

  await send("Emulation.setDeviceMetricsOverride", {
    width: WIDTH,
    height: 844,
    deviceScaleFactor: 1,
    mobile: false,
  });

  const index = await (await fetch(`${base}/runs/index.json`)).json();
  const pages = ["/", ...index.runs.map((run) => `/run/${run.id}`)];
  for (const path of pages) {
    await send("Page.navigate", { url: base + path });
    let ready = false;
    for (let tries = 0; tries < 50 && !ready; tries++) {
      await sleep(100);
      ready = await evaluate("document.querySelector('[data-section]') !== null");
    }
    const widths = { "as opened": ready ? await extra() : null };
    if (path !== "/") {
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
