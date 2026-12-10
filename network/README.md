# The network's trusted nodes

[The list](trusted-nodes.json) names the nodes whose attestations [Atelier](../README.md)'s registry counts. It is empty today: no node has been added yet.

A node attests a run by writing a record that pins the run record's address and hash ([`lexicons/`](../lexicons/README.md)). The registry then shows the run in one of three states:

| State | When |
|---|---|
| Attested | The node that the run record names is on this list and has attested that version of the record. Only attested runs appear in the registry's list of runs |
| Awaiting | The registry indexed the run less than 24 hours ago and has no such attestation yet |
| Unattested | 24 hours have passed without one. A run whose node is not on this list ends here |

An attestation from an account that is not on the list is ignored.

## The file

```json
{
 "schema_version": 1,
 "nodes": [
  {"did": "did:plc:...", "name": "...", "operator": "did:plc:...", "added": "YYYY-MM-DD"}
 ]
}
```

The registry reads each entry's `did` and nothing else. The other fields are for people who read the list.

A node joins by pull request, which the maintainers review. Removing a node leaves its runs in place, unattested.

## Before you change it

- The registry reads the list once per process, from its own image ([`ingest.py`](../api/app/net/ingest.py)), so a change reaches a deployed registry only when it is built and started again. [The host guide](../infra/README.md) has the commands.
- At every start the registry tells Tap, which feeds it the network's records, to follow each listed node's repository. Tap would not find a node otherwise, because a node's repository holds attestations and no run record.
- The registry reads only a list whose `schema_version` is 1, and raises on any other.
- A test that needs a trusted node writes a list of its own and points the registry at it with `TRUSTED_NODES_FILE`.
