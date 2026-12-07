#!/usr/bin/env bash
# Run as root on a VM made from the workspace snapshot, before any workspace container starts, with
# the image's tag as its argument. Safe to run twice. Self-contained: the API sends this file's text
# to the VM. Exits non-zero if the image is not there at the end.
set -euo pipefail
image=$1

# A saved snapshot loses what Docker wrote to its own store, so the image rides in it as a file.
# Always load: a restored daemon can hold a stale tag for an image whose layers are gone.
gunzip -c /opt/atelier-ws/image.tar.gz | docker load >/dev/null
docker image inspect "$image" >/dev/null || { echo "vm-up: $image is not in Docker after the load" >&2; exit 1; }

# insert TOOL CHAIN RULE...: adds the rule at the top of its chain unless it is already there.
insert() {
  local tool=$1 chain=$2
  shift 2
  "$tool" -C "$chain" "$@" 2>/dev/null || "$tool" -I "$chain" "$@"
}

for tool in iptables ip6tables; do
  for iface in 'br-+' docker0; do
    # A container must not open a connection to the VM itself: Boat's agent server (8911) runs
    # commands as root, and sshd (22) is open too. Replies to the VM's own connections still pass.
    insert "$tool" INPUT -i "$iface" -m conntrack --ctstate NEW -j DROP
    # No workspace reaches a Boat agent server on any other host either. Outbound 22 stays open:
    # workspaces ssh to the GPU box. The chain is absent when Docker has no rules for that family.
    if "$tool" -n -L DOCKER-USER >/dev/null 2>&1; then
      insert "$tool" DOCKER-USER -i "$iface" -p tcp --dport 8911 -j DROP
    fi
  done
done
