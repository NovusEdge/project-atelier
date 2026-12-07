"""Creates and deletes the GPU box on Verda: the one cloud-specific file. The API runs it as
GPU_BOX_COMMAND; an operator runs `init` once. Reads VERDA_CLIENT_ID and VERDA_CLIENT_SECRET.

  uv run --with verda==1.25.0 infra/gpu/box.py init ADMIN_PUBKEY --location FIN-03 [--size 150]
  uv run --with verda==1.25.0 infra/gpu/box.py up NAME [--spot]
  uv run --with verda==1.25.0 infra/gpu/box.py down NAME
  uv run --with verda==1.25.0 infra/gpu/box.py list

`init` registers the admin key and creates the cache volume, once. `up` finds the instance called
NAME or creates it in the volume's location with the volume attached, from the first type in
stock; it waits for `running` and prints {"id", "host", "type", "location"}. It exits 3 while no
type is in stock or the volume is still attached to another instance. `down` deletes every
instance called NAME with its OS volume, and keeps the cache volume. NAME must start with
atelier-gpu-, so no other instance on the account can be named.
"""

import argparse
import json
import os
import sys
import time

KEY_NAME = "atelier-gpu-admin"
VOLUME_NAME = "atelier-gpu-cache"
PREFIX = "atelier-gpu-"
# Hopper only: Halo's image is its Hopper build. The H200 is the fallback when no H100 is in stock.
TYPES = ["1H100.80S.30V", "1H100.80S.32V", "1H200.141S.44V"]
LOCATIONS = ["FIN-01", "FIN-02", "FIN-03"]
# Verda's CLI docs name images like `ubuntu-24.04-cuda-13.0-open-docker`, which fail on create with
# "Operating system or volume not found"; the ids that work are the `image_type` values of GET /v1/images.
IMAGE = "24.04.cuda13.4.docker"
NO_STOCK = 3
POLL_S = 10


def client():
    from verda import VerdaClient  # here, so that the tests run without the SDK

    return VerdaClient(os.environ["VERDA_CLIENT_ID"], os.environ["VERDA_CLIENT_SECRET"])


def _named(items, name):
    return next((i for i in items if i.name == name), None)


def _required(items, name, what):
    found = _named(items, name)
    if found is None:
        raise SystemExit(f"no {what} named {name}: run box.py init")
    return found


def _check_name(name: str) -> None:
    if not name.startswith(PREFIX) or name == PREFIX:
        raise SystemExit(f"{name!r} is not a box name: it must start with {PREFIX}")


def init(v, pubkey_path: str, location: str, size: int) -> dict:
    with open(pubkey_path) as f:
        key = _named(v.ssh_keys.get(), KEY_NAME) or v.ssh_keys.create(KEY_NAME, f.read().strip())
    volume = _named(v.volumes.get(), VOLUME_NAME) or v.volumes.create("NVMe", VOLUME_NAME, size, location=location)
    return {"ssh_key_id": key.id, "volume_id": volume.id, "location": volume.location, "size": volume.size}


def _create(v, name: str, spot: bool):
    volume = _required(v.volumes.get(), VOLUME_NAME, "volume")
    key = _required(v.ssh_keys.get(), KEY_NAME, "SSH key")
    if volume.instance_id:
        print(f"the cache volume is still attached to {volume.instance_id}", file=sys.stderr)
        raise SystemExit(NO_STOCK)
    chosen = next((t for t in TYPES if v.instances.is_available(t, is_spot=spot, location_code=volume.location)), None)
    if chosen is None:
        print(f"no {'spot' if spot else 'on-demand'} {', '.join(TYPES)} in {volume.location}", file=sys.stderr)
        raise SystemExit(NO_STOCK)
    os_volume = {"name": f"{name}-os", "size": 200}
    if spot:
        # Without this an evicted spot box leaves its OS volume detached and still billed. Verda rejects the
        # field on on-demand instances ("Spot volume removal policy is not allowed for non-spot contract").
        os_volume["on_spot_discontinue"] = "delete_permanently"
    return v.instances.create(
        instance_type=chosen, image=IMAGE, hostname=name, description="atelier GPU box (infra/gpu/box.py)",
        ssh_key_ids=[key.id], location=volume.location, existing_volumes=[volume.id], os_volume=os_volume,
        is_spot=spot,
    )


def up(v, name: str, spot: bool = False) -> dict:
    _check_name(name)
    inst = next((i for i in v.instances.get() if i.hostname == name), None) or _create(v, name, spot)
    deadline = time.monotonic() + 900
    while inst.status != "running":
        if time.monotonic() > deadline:
            raise SystemExit(f"{name} is not running after 15 minutes (status {inst.status}); run down")
        time.sleep(POLL_S)
        inst = v.instances.get_by_id(inst.id)
    return {"id": inst.id, "host": inst.ip, "type": inst.instance_type, "location": inst.location}


def down(v, name: str) -> list:
    _check_name(name)
    deleted = []
    for inst in v.instances.get():
        if inst.hostname != name:
            continue
        # Naming only the OS volume deletes it for good and leaves the cache volume attached to
        # nothing. A volume left out of the list is trashed, and cannot be attached again.
        volumes = [inst.os_volume_id] if inst.os_volume_id else None
        v.instances.action(inst.id, "delete", volume_ids=volumes, delete_permanently=bool(volumes))
        deleted.append(inst.id)
    return deleted


def show(v) -> dict:
    volume = _named(v.volumes.get(), VOLUME_NAME)
    return {
        "instances": [{"name": i.hostname, "id": i.id, "status": i.status, "host": i.ip}
                      for i in v.instances.get() if i.hostname.startswith(PREFIX)],
        "volume": volume and {"id": volume.id, "location": volume.location, "size": volume.size,
                              "attached_to": volume.instance_id, "device": volume.target},
        "stock": {loc: [t for t in TYPES if v.instances.is_available(t, location_code=loc)] for loc in LOCATIONS},
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_init = sub.add_parser("init")
    p_init.add_argument("admin_pubkey")
    p_init.add_argument("--location", required=True, choices=LOCATIONS)
    p_init.add_argument("--size", type=int, default=150, help="GiB; Verda can grow a volume, never shrink one")
    p_up = sub.add_parser("up")
    p_up.add_argument("name")
    p_up.add_argument("--spot", action="store_true")
    sub.add_parser("down").add_argument("name")
    sub.add_parser("list")
    a = ap.parse_args()
    v = client()
    if a.cmd == "init":
        out = init(v, a.admin_pubkey, a.location, a.size)
    elif a.cmd == "up":
        out = up(v, a.name, a.spot)
    elif a.cmd == "down":
        out = {"deleted": down(v, a.name)}
    else:
        out = show(v)
    print(json.dumps(out))


if __name__ == "__main__":
    main()
