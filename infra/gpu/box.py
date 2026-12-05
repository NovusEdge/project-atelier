"""Create or delete the warm Verda GPU box. Reads VERDA_CLIENT_ID and VERDA_CLIENT_SECRET from the environment.

  uv run --with verda==1.25.0 infra/gpu/box.py up STATE ADMIN_PUBKEY [--spot] [--type TYPE ...]
  uv run --with verda==1.25.0 infra/gpu/box.py down STATE

`up` takes the first --type in stock in any location, waits for `running` and writes the instance's id, IP and
volume to STATE. `down` deletes the instance, its OS volume and the SSH key that `up` registered.
"""

import argparse
import json
import os
import sys
import time

from verda import VerdaClient
from verda.constants import Actions, InstanceStatus

# setup.sh pulls the Hopper image, so only Hopper types belong here.
DEFAULT_TYPES = ["1H100.80S.30V", "1H100.80S.32V"]
LOCATIONS = ["FIN-01", "FIN-02", "FIN-03"]
# Verda's CLI docs name images like `ubuntu-24.04-cuda-13.0-open-docker`, which fail on create with
# "Operating system or volume not found"; the ids that work are the `image_type` values of GET /v1/images.
IMAGE = "24.04.cuda13.4.docker"
NAME = "ph-gpu"


def client() -> VerdaClient:
    return VerdaClient(os.environ["VERDA_CLIENT_ID"], os.environ["VERDA_CLIENT_SECRET"])


def save(path: str, state: dict) -> None:
    with open(path, "w") as f:
        json.dump(state, f, indent=2)


def up(state_path: str, pubkey_path: str, types: list[str], spot: bool) -> None:
    v = client()
    market = "spot" if spot else "on-demand"
    choice = next(
        ((t, loc) for t in types for loc in LOCATIONS if v.instances.is_available(t, is_spot=spot, location_code=loc)),
        None,
    )
    if choice is None:
        sys.exit(f"no {market} {types} in {LOCATIONS}; try --spot or --type 1H200.141S.44V")
    instance_type, location = choice
    with open(pubkey_path) as f:
        key = v.ssh_keys.create(f"{NAME}-admin", f.read().strip())
    state = {"ssh_key_id": key.id, "instance_type": instance_type, "location": location, "market": market}
    # Saved before create() so that `down` can still remove the key if create fails.
    save(state_path, state)
    os_volume = {"name": f"{NAME}-os", "size": 200}
    if spot:
        # Without this an evicted spot box leaves its OS volume detached and still billed. Verda rejects the
        # field on on-demand instances ("Spot volume removal policy is not allowed for non-spot contract").
        os_volume["on_spot_discontinue"] = "delete_permanently"
    inst = v.instances.create(
        instance_type=instance_type,
        image=IMAGE,
        hostname=NAME,
        description="atelier warm GPU box (infra/gpu)",
        ssh_key_ids=[key.id],
        location=location,
        os_volume=os_volume,
        is_spot=spot,
    )
    state["instance_id"] = inst.id
    save(state_path, state)
    deadline = time.monotonic() + 900
    while inst.status != InstanceStatus.RUNNING:
        if time.monotonic() > deadline:
            sys.exit(f"{inst.id} not running after 15 min (status {inst.status}); run `down`")
        time.sleep(10)
        inst = v.instances.get_by_id(inst.id)
    state.update(ip=inst.ip, os_volume_id=inst.os_volume_id)
    save(state_path, state)
    print(json.dumps(state, indent=2))


def down(state_path: str) -> None:
    v = client()
    with open(state_path) as f:
        state = json.load(f)
    if "instance_id" in state:
        inst = v.instances.get_by_id(state["instance_id"])
        volumes = [inst.os_volume_id] if inst.os_volume_id else None
        v.instances.action(inst.id, Actions.DELETE, volume_ids=volumes, delete_permanently=bool(volumes))
        print("deleted instance", inst.id, "and volume", volumes)
    v.ssh_keys.delete_by_id(state["ssh_key_id"])
    print("deleted ssh key", state["ssh_key_id"])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_up = sub.add_parser("up")
    p_up.add_argument("state")
    p_up.add_argument("admin_pubkey")
    p_up.add_argument("--spot", action="store_true")
    p_up.add_argument("--type", dest="types", action="append", help=f"preference order; default {DEFAULT_TYPES}")
    p_down = sub.add_parser("down")
    p_down.add_argument("state")
    args = ap.parse_args()
    if args.cmd == "up":
        up(args.state, args.admin_pubkey, args.types or DEFAULT_TYPES, args.spot)
    else:
        down(args.state)


if __name__ == "__main__":
    main()
