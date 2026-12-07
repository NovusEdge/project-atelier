# The network's trusted nodes

`trusted-nodes.json` lists the nodes whose attestations the registry counts. A run attested by a
node on this list is shown as attested and can enter a dataset. Any other run is shown as
unattested after 24 hours and stays out of datasets.

Each entry is `{"did": "...", "name": "...", "operator": "...", "added": "YYYY-MM-DD"}`. A node
joins by pull request, which the maintainers review. Removing a node leaves its runs in place,
unattested.
