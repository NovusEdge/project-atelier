import { afterEach, describe, expect, it, vi } from "vitest";
import { PREVIEW } from "../testing/net";
import {
  addNode,
  knownNodes,
  nodeFile,
  nodeOrigin,
  nodeRuns,
  openRun,
  publisherAllowed,
  rebuildRun,
  removeNode,
} from "./node";

afterEach(() => vi.unstubAllGlobals());

describe("nodeOrigin", () => {
  it.each([
    ["https://node.example/some/path", false, "https://node.example"],
    ["http://127.0.0.1:8000", true, "http://127.0.0.1:8000"],
    ["http://127.0.0.1:8000", false, null],
    ["http://node.example", true, null],
    ["javascript:alert(1)", true, null],
    ["not an address", true, null],
  ])("%s with dev=%s gives %s", (input, dev, want) => {
    expect(nodeOrigin(input as string, dev as boolean)).toBe(want);
  });
});

describe("node URLs", () => {
  it("opens and rebuilds a run with a POST", async () => {
    const calls: [string, string | undefined][] = [];
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      calls.push([url, init?.method]);
      return Response.json(PREVIEW);
    });
    await openRun("https://n.example", "r");
    await rebuildRun("https://n.example", "r");
    expect(calls).toEqual([
      ["https://n.example/api/node/runs/r/open", "POST"],
      ["https://n.example/api/node/runs/r/rebuild", "POST"],
    ]);
  });

  it("encodes each segment of a run id and a file path", async () => {
    const fetched: string[] = [];
    vi.stubGlobal("fetch", async (url: string) => {
      fetched.push(url);
      return new Response("x");
    });
    await nodeFile("https://n.example", "a b/../c", "dir/we ird#name?.json");
    expect(fetched).toEqual([
      "https://n.example/api/node/runs/a%20b/../c/files/dir/we%20ird%23name%3F.json",
    ]);
  });

  it("sends the browser's login for the node with every call", async () => {
    const inits: (RequestInit | undefined)[] = [];
    vi.stubGlobal("fetch", async (_url: string, init?: RequestInit) => {
      inits.push(init);
      return new Response("[]");
    });
    await nodeRuns("https://n.example");
    await nodeFile("https://n.example", "r", "a.json");
    expect(inits.map((init) => init?.credentials)).toEqual(["include", "include"]);
  });

  it("asks the node whether it attests for an account", async () => {
    const fetched: string[] = [];
    vi.stubGlobal("fetch", async (url: string) => {
      fetched.push(url);
      return Response.json({ allowed: false });
    });
    expect(await publisherAllowed("https://n.example", "did:plc:abc")).toBe(false);
    expect(fetched).toEqual(["https://n.example/api/node/publishers/did%3Aplc%3Aabc"]);
  });

  it("gives the node's own reason, ended with a full stop, and the status", async () => {
    vi.stubGlobal("fetch", async () => Response.json({ detail: "no" }, { status: 409 }));
    const error = await openRun("https://n.example", "x").catch((e) => e);
    expect(error.message).toBe("no.");
    expect(error.status).toBe(409);
  });
});

describe("the list of nodes", () => {
  it("keeps each node once and forgets a removed one", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => store.set(key, value),
    });
    addNode("https://a.example");
    addNode("https://a.example");
    addNode("https://b.example");
    expect(knownNodes()).toEqual(["https://a.example", "https://b.example"]);
    expect(removeNode("https://a.example")).toEqual(["https://b.example"]);
  });

  it("stores the list with a schema version, and reads the bare list an older version stored", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => store.set(key, value),
    });
    addNode("https://a.example");
    expect(JSON.parse(store.get("atelier.nodes") as string)).toEqual({
      schema_version: 1,
      nodes: ["https://a.example"],
    });
    store.set("atelier.nodes", JSON.stringify(["https://old.example"]));
    expect(knownNodes()).toEqual(["https://old.example"]);
    expect(addNode("https://b.example")).toEqual(["https://old.example", "https://b.example"]);
  });

  it("is empty where the browser keeps no storage", () => {
    expect(knownNodes()).toEqual([]);
  });
});
