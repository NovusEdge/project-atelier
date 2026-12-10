# Lexicons

The AT Protocol record types that [Atelier](../README.md) publishes runs with. A lexicon is a JSON file that says what a record of one type must hold. The person who publishes a run writes a run record to their own repository, the node that ran it writes an attestation to its own, and a registry reads both.

| Record | Written by | Says |
|---|---|---|
| [`dev.khimani.atelier.run`](dev/khimani/atelier/run.json) | The person who publishes a run | A finished run: its kind, its licence, the node that ran it, and its bundle's files as blobs. The record's key is the CID of the `bundle.json` blob |
| [`dev.khimani.atelier.attestation`](dev/khimani/atelier/attestation.json) | A node | That a run record names files the node ran and holds, and that they passed its checks, which it lists. Its key is the run record's key |
| [`dev.khimani.atelier.node`](dev/khimani/atelier/node.json) | A node, under the one key `self` | The node's name, description and operator |

[`com.atproto.repo.strongRef`](com/atproto/repo/strongRef.json) is AT Protocol's own type for a reference that pins a record's CID. It is here because the three records refer to it.

## Who reads these files

- [The API](../api/README.md) checks run records and attestations against them, on a node before it attests and on the registry at ingest ([`lexicon.py`](../api/app/net/lexicon.py)). Tests: `cd api && uv run pytest -q tests/test_lexicon.py`.
- [The web app](../web/README.md) writes the run record through [TypeScript modules generated from them](../web/src/lexicons/).

## Before you change one

- After any edit here, run `cd web && pnpm lex` and commit the generated modules. `just ci-web` fails on a stale copy, and on a lexicon added without its generated modules.
- The API's checker covers only the parts of the lexicon language these files use. A lexicon that uses another part raises an error instead of passing unchecked, so a new kind of field or constraint needs [`lexicon.py`](../api/app/net/lexicon.py) extended first.
- Every record carries `schemaVersion`, fixed at 1.
- The type names sit under the maintainer's own domain for now, and [the principles](https://atelier.tngl.sh/docs/principles/) say they move to the project's domain before anyone else publishes. A record's type name is inside the record, so a rename changes every record's hash. In application code the names are spelled only here, in the constants at the top of [`atproto.py`](../api/app/net/atproto.py) and in the generated TypeScript. `git grep -l dev.khimani` lists the tests and compose settings that spell them out too.
