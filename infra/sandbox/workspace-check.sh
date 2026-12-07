#!/usr/bin/env bash
# Run as root on a VM made from the workspace snapshot, with the image's tag as its argument,
# then the addresses of other VMs whose port 8911 must not answer a workspace.
# Prints one JSON line per check and exits 1 if any failed. Removes what it starts.
set -uo pipefail
image=$1
failed=0
say() { printf '{"check": "%s", "ok": %s, "value": %s}\n' "$1" "$2" "$3"; [ "$2" = true ] || failed=1; }
q() { python3 -c 'import json, sys; print(json.dumps(sys.argv[1]))' "$1"; }

start=$(date +%s)
if ! up_out=$(bash /root/vm-up.sh "$image" 2>&1); then
  say vm_up false "$(q "$up_out")"
  exit 1
fi
say vm_up true "$(( $(date +%s) - start ))"

rules=""
for tool in iptables ip6tables; do
  for iface in 'br-+' docker0; do
    "$tool" -C INPUT -i "$iface" -m conntrack --ctstate NEW -j DROP 2>/dev/null || rules="$rules $tool/$iface"
  done
done
[ -z "$rules" ] && say firewall_rules_installed true '""' || say firewall_rules_installed false "$(q "missing:$rules")"

# Two capped workspaces, each with three busy loops, competing for a 4-CPU VM at once.
for t in a b; do
  docker network create "ws-$t" >/dev/null
  docker run -d --init --name "ws-$t" --network "ws-$t" --cpus 1.5 --memory 3g --memory-swap 3g \
    "$image" sh -c 'yes >/dev/null & yes >/dev/null & yes >/dev/null & sleep infinity' >/dev/null
done
sleep 10
stats=$(docker stats --no-stream --format '{{.Name}} {{.CPUPerc}}' ws-a ws-b | tr '\n' ' ')
cpu_ok=$(docker stats --no-stream --format '{{.CPUPerc}}' ws-a ws-b | tr -d '%' |
  awk '{ n++; if ($1 > 165 || $1 < 120) bad=1 } END { print (n == 2 && !bad) ? "true" : "false" }')
say two_capped_at_once "$cpu_ok" "$(q "$stats")"

# Isolation: a server in ws-b answers its own host and the VM, never ws-a.
docker exec -d ws-b python3 -m http.server 8080
sleep 2
ip_b=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' ws-b)
curl -s -m 5 -o /dev/null "http://$ip_b:8080" && say vm_reaches_ws_b true "$(q "$ip_b")" || say vm_reaches_ws_b false "$(q "$ip_b")"
docker exec ws-a curl -s -m 5 -o /dev/null "http://$ip_b:8080" && say ws_a_cannot_reach_ws_b false '""' || say ws_a_cannot_reach_ws_b true '""'

# What on the VM itself answers a workspace: every TCP port listening on the VM, tried from ws-a
# through its network's gateway.
gw=$(docker network inspect ws-a -f '{{(index .IPAM.Config 0).Gateway}}')
open=""
for port in $(ss -ltnH | awk '{print $4}' | sed 's/.*://' | sort -un); do
  docker exec ws-a timeout 3 bash -c "</dev/tcp/$gw/$port" 2>/dev/null && open="$open $port"
done
[ -z "$open" ] && say vm_ports_from_workspace true '""' || say vm_ports_from_workspace false "$(q "$open")"

# Boat's agent server (8911) and sshd (22) on every address of this VM, and 8911 on the addresses
# of other VMs, which this script receives after the image tag.
own=$(ip -o addr show scope global | awk '$2 !~ /^(docker|br-)/ {sub(/\/.*/, "", $4); print $4}')
reached=""
for addr in $own; do
  for port in 8911 22; do
    docker exec ws-a timeout 3 bash -c "</dev/tcp/$addr/$port" 2>/dev/null && reached="$reached $addr:$port"
  done
done
for addr in "${@:2}"; do
  docker exec ws-a timeout 3 bash -c "</dev/tcp/$addr/8911" 2>/dev/null && reached="$reached $addr:8911"
done
[ -z "$reached" ] && say boat_agent_ports_from_workspace true '""' || say boat_agent_ports_from_workspace false "$(q "$reached")"

# Information only: the VM host's sshd answers through the default route, and workspaces need
# outbound 22 for the GPU box.
route_gw=$(ip route | awk '/default/ {print $3; exit}')
docker exec ws-a timeout 3 bash -c "</dev/tcp/$route_gw/22" 2>/dev/null && ssh_state=open || ssh_state=closed
say default_route_ssh_info true "$(q "$route_gw:22 $ssh_state")"

code=$(docker exec ws-a curl -s -m 10 -o /dev/null -w '%{http_code}' https://boat.dev)
case $code in 2*|3*) say workspace_reaches_internet true "$(q "$code")" ;; *) say workspace_reaches_internet false "$(q "$code")" ;; esac

# The cloud metadata address must not answer a workspace (it can hold the VM's credentials).
meta=$(docker exec ws-a curl -s -m 3 -o /dev/null -w '%{http_code}' http://169.254.169.254/ 2>/dev/null)
case $meta in 2*|3*|4*|5*) say metadata_unreachable false "$(q "$meta")" ;; *) say metadata_unreachable true "$(q "$meta")" ;; esac

tools=$(docker exec -u ph ws-a sh -c 'claude --version; pi --version; godot --headless --version' 2>&1 | tr '\n' ' ')
docker exec -u ph ws-a sh -c 'claude --version && pi --version' >/dev/null 2>&1 && say agents_run_as_ph true "$(q "$tools")" || say agents_run_as_ph false "$(q "$tools")"

for t in a b; do docker rm -f "ws-$t" >/dev/null; docker network rm "ws-$t" >/dev/null; done
exit $failed
