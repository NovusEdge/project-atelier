import { createFileRoute } from "@tanstack/react-router";
import { type FormEvent, useState } from "react";
import { addNode, knownNodes, nodeOrigin, removeNode } from "../net/node";
import { Page } from "../net/page";

export const Route = createFileRoute("/nodes")({ component: Nodes });

function Nodes() {
  const [nodes, setNodes] = useState(knownNodes);
  const [input, setInput] = useState("");
  const [error, setError] = useState<string | null>(null);
  const add = (event: FormEvent) => {
    event.preventDefault();
    const origin = nodeOrigin(input, import.meta.env.DEV);
    if (!origin) {
      setError("A node's address starts with https://, or with http://127.0.0.1 while developing.");
      return;
    }
    setNodes(addNode(origin));
    setInput("");
    setError(null);
  };
  return (
    <Page title="Nodes">
      <p className="max-w-[60ch] text-ink-2">
        The nodes you publish from. This browser keeps the list, and nobody else sees it.
      </p>
      <ul className="grid grid-cols-1 gap-0">
        {nodes.map((node) => (
          <li key={node} className="row">
            <span className="break-all">{node}</span>
            <button type="button" className="btn light" onClick={() => setNodes(removeNode(node))}>
              Remove
            </button>
          </li>
        ))}
      </ul>
      <form onSubmit={add} className="grid max-w-[60ch] grid-cols-1 gap-2">
        <input
          className="input"
          aria-label="Node address"
          placeholder="https://node.example"
          value={input}
          onChange={(event) => setInput(event.target.value)}
        />
        <button type="submit" className="btn">
          Add node
        </button>
        {error && <p className="err">{error}</p>}
      </form>
    </Page>
  );
}
