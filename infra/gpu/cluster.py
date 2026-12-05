"""Verda on-demand GPU clusters: the scale-out pool. Same Slurm and run-job as the warm box, many nodes.

  uv run --with verda==1.25.0 infra/gpu/cluster.py types               cluster types, prices and stock
  uv run --with verda==1.25.0 infra/gpu/cluster.py up STATE ADMIN_PUBKEY --type 16H200 --yes
  uv run --with verda==1.25.0 infra/gpu/cluster.py get STATE           status, jumphost IP, worker nodes
  uv run --with verda==1.25.0 infra/gpu/cluster.py down STATE          deletes the cluster and its admin key

Reads VERDA_CLIENT_ID and VERDA_CLIENT_SECRET. The smallest clusters are 16 GPUs at $116/h (H200) or
$164.6/h (B200), so `up` refuses without --yes and prints the hourly price first. The shared volume is
created at --volume-gb (default 1000); the API's own default is 30 TB.

After `up`: from the jumphost (the Slurm login node), copy run-job, the job secret and ph's key as on the
warm box (README), write the cluster's GPUs per node to /opt/ph/gpu_count and its node count to
/opt/ph/nodes, and point PH_DATA at the shared volume so every node sees /data.
"""

import argparse
import json
import os
import sys

from verda import VerdaClient

NAME = "atelier-cluster"
IMAGE = "ubuntu-24.04-cuda-13.2-cluster-k8s-slinky"  # Slurm (Slinky) on the cluster's Kubernetes


def client() -> VerdaClient:
    return VerdaClient(os.environ["VERDA_CLIENT_ID"], os.environ["VERDA_CLIENT_SECRET"])


def types(v: VerdaClient) -> None:
    stock = {}
    for loc in ("FIN-01", "FIN-02", "FIN-03"):
        for t in v.clusters.get_availabilities(location_code=loc):
            stock.setdefault(t, []).append(loc)
    for t in sorted(v.cluster_types.get(), key=lambda t: t.price_per_hour):
        n = t.gpu["number_of_gpus"]
        print(f"{t.cluster_type:10} {n:4d}x {t.name:22} ${t.price_per_hour:8.1f}/h  ${t.price_per_hour / n:5.2f}/GPU-h  "
              f"in stock: {', '.join(stock.get(t.cluster_type, [])) or '-'}")


def up(v: VerdaClient, state_path: str, pubkey_path: str, cluster_type: str, volume_gb: int, yes: bool) -> None:
    if os.path.exists(state_path):
        sys.exit(f"{state_path} exists: a cluster may already be up")
    t = next((t for t in v.cluster_types.get() if t.cluster_type == cluster_type), None)
    if t is None:
        sys.exit(f"unknown cluster type {cluster_type}")
    loc = next((loc for loc in ("FIN-03", "FIN-02", "FIN-01")
                if cluster_type in v.clusters.get_availabilities(location_code=loc)), None)
    if loc is None:
        sys.exit(f"{cluster_type} is not in stock")
    print(f"{cluster_type} in {loc}: ${t.price_per_hour}/h while it exists")
    if not yes:
        sys.exit("refusing without --yes")
    with open(pubkey_path) as f:
        key = v.ssh_keys.create(f"{NAME}-admin", f.read().strip())
    state = {"ssh_key_id": key.id, "cluster_type": cluster_type, "location": loc}
    with open(state_path, "w") as f:  # written before create, so `down` can clean up a half-made cluster
        json.dump(state, f)
    c = v.clusters.create(cluster_type, IMAGE, NAME, description="atelier scale-out pool",
                          ssh_key_ids=[key.id], location=loc, shared_volume_size=volume_gb)
    state["cluster_id"] = c.id
    with open(state_path, "w") as f:
        json.dump(state, f)
    print(json.dumps(state))


def get(v: VerdaClient, state_path: str) -> None:
    state = json.load(open(state_path))
    c = v.clusters.get_by_id(state["cluster_id"])
    print(json.dumps({"status": c.status, "jumphost": c.ip, "nodes": [(n.hostname, n.status, n.private_ip)
                                                                      for n in c.worker_nodes],
                      "volumes": [(s.name, s.size_in_gigabytes, s.mount_point) for s in c.shared_volumes]}))


def down(v: VerdaClient, state_path: str) -> None:
    state = json.load(open(state_path))
    if "cluster_id" in state:
        v.clusters.delete(state["cluster_id"])
        print("deleted cluster", state["cluster_id"])
    v.ssh_keys.delete_by_id(state["ssh_key_id"])
    print("deleted ssh key", state["ssh_key_id"])
    os.remove(state_path)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("types")
    p = sub.add_parser("up")
    p.add_argument("state")
    p.add_argument("admin_pubkey")
    p.add_argument("--type", default="16H200")
    p.add_argument("--volume-gb", type=int, default=1000)
    p.add_argument("--yes", action="store_true", help="accept the hourly price")
    for name in ("get", "down"):
        sub.add_parser(name).add_argument("state")
    a = ap.parse_args()
    v = client()
    if a.cmd == "types":
        types(v)
    elif a.cmd == "up":
        up(v, a.state, a.admin_pubkey, a.type, a.volume_gb, a.yes)
    elif a.cmd == "get":
        get(v, a.state)
    else:
        down(v, a.state)


if __name__ == "__main__":
    main()
