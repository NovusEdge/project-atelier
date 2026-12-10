# The local AT Protocol network

In [Atelier](../README.md) a node's owner publishes a run as a record in their own AT Protocol repository, the node attests it, and a registry indexes it. This folder starts the network that flow needs, on your machine: a PLC directory and a reference PDS from Bluesky's [`@atproto/dev-env`](https://www.npmjs.com/package/@atproto/dev-env), with two accounts, a publisher (`alice.test`) and a node (`node.test`).

Nothing in this repository publishes to the real network from a test. The API's unit tests replace the network with [a fake in memory](../api/tests/fakenet.py), and the one test that uses real HTTP runs against this local network.

## Run the test

From the repository root, with Node and pnpm installed:

```sh
just e2e
```

It installs this folder's one dependency and runs [`test_publish.py`](../api/tests_e2e/test_publish.py). The test starts [`network.mjs`](network.mjs), then a node and a registry in one process on SQLite, and publishes [the example test run](../fixtures/README.md) the way the web app does: it uploads the files to the PDS, writes the record, has the node attest it, and checks that the registry indexed and mirrored it. `just test` and `just ci` both include it.

## Try the flow by hand

```sh
just devnet
```

This runs the same network until you stop it. It prints one line that starts with `ATELIER_NET` and holds, as JSON, the addresses of the PDS and the PLC directory and each account's handle, DID and password.

To point a node and a registry at it, both need `PLC_URL` set to the PLC address and `ALLOW_PRIVATE_NETWORK=true`, because attestation resolves the publisher's PDS through PLC and refuses a private address otherwise. The node also needs `NODE_DID`, `NODE_APP_PASSWORD` and `NODE_PUBLISHERS` from that line. The web app needs `VITE_HANDLE_RESOLVER` (the PDS) and `VITE_PLC_URL`. [`api/`](../api/README.md) and [`web/`](../web/README.md) say how to start each.

## Before you change it

The test finds the network by the `ATELIER_NET` line, which it waits up to 120 seconds for, and reads the addresses and accounts from its JSON. A change to [`network.mjs`](network.mjs) has to keep that line and its fields.
