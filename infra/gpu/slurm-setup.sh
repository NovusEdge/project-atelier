#!/usr/bin/env bash
# Single-node Slurm on a GPU box, so jobs are queued and placed by Slurm, the same way they are on a
# Verda cluster (its Slurm image). Run as root on the box; setup.sh calls it. Safe to re-run.
#
# Each GPU is 4 shards (gres shard), one shard being a quarter-GPU "share"; a whole GPU is shard:4.
# gres gpu is configured only because Slurm requires it for shard: run-job never requests it, since
# Slurm 23.11 does not keep gpu and shard on the same GPU exclusive (tested: a gpu:1 job started next to
# four shard:1 jobs). Jobs bigger than a node take whole nodes with --exclusive. Memory per shard is enforced by the job itself (PH_MEM_FRACTION, set by run-job).
set -euo pipefail
SHARDS_PER_GPU=${SHARDS_PER_GPU:-4}
MAX_MINUTES=${MAX_MINUTES:-1440}  # a backstop; each job ends at its own timeout

export DEBIAN_FRONTEND=noninteractive
# The packages are kept on the cache volume, so every box after the first installs them offline.
# They install as root, so they sit beside /data on the volume, never inside it: a job mounts
# /data read-write and could plant a package there that every later box would install.
if mountpoint -q "${PH_CACHE:-/mnt/cache}"; then
  default_debs="${PH_CACHE:-/mnt/cache}/apt/slurm"
else
  default_debs=/var/cache/atelier/slurm
fi
debs=${PH_DEBS_DIR:-$default_debs}

# A new box runs apt in the background for its first minutes (cloud-init, unattended upgrades): the
# first live boot failed on /var/lib/apt/lists/lock. Waiting on the locks is apt-get's own job;
# the retry covers the lists lock, which DPkg::Lock::Timeout does not.
apt_wait() {
  for _ in $(seq 60); do
    apt-get -o DPkg::Lock::Timeout=300 "$@" && return 0
    sleep 5
  done
  return 1
}

# The kept set is trusted only while every file is the one downloaded: SHA256SUMS is written at
# download time and lists exactly the .deb files present.
kept_set_is_intact() {
  [ -s "$debs/SHA256SUMS" ] || return 1
  (cd "$debs" && sha256sum -c --quiet SHA256SUMS >/dev/null 2>&1 &&
    [ "$(ls -- *.deb 2>/dev/null)" = "$(awk '{print $2}' SHA256SUMS)" ])
}

# By name, from the kept folder as apt's archive cache. Naming the .deb files fails under
# --no-download: apt prefers the repository's copy of a package at the same version over the file
# and then has nothing to fetch it with ("Unable to fetch some archives").
install_kept_set() {
  apt_wait install -y -qq --no-download --no-install-recommends \
    -o Dir::Cache::archives="$debs" slurm-wlm munge >/dev/null
}

# A set that is missing, altered or no longer installs (Verda changed its image) is fetched again
# into a folder of its own and swapped in only once complete, so a failure here, a lock included,
# never costs the kept packages.
fetch_set() {
  rm -rf "$debs.new" && mkdir -p "$debs.new/partial"
  apt_wait update -qq
  apt_wait install -y -qq --no-install-recommends --download-only \
    -o Dir::Cache::archives="$debs.new" slurm-wlm munge >/dev/null
  (cd "$debs.new" && sha256sum -- *.deb > SHA256SUMS)
  rm -rf "$debs" && mv "$debs.new" "$debs"
}

keep_slurm_packages() {
  mkdir -p "$(dirname "$debs")"
  if kept_set_is_intact && install_kept_set; then
    return
  fi
  fetch_set
  install_kept_set
}

case "${1:-}" in
  --debs-dir) echo "$debs"; exit 0 ;;
  --debs-only) keep_slurm_packages; exit 0 ;;
esac
keep_slurm_packages

[ -s /etc/munge/munge.key ] || { dd if=/dev/urandom bs=1 count=1024 of=/etc/munge/munge.key 2>/dev/null; }
chown munge:munge /etc/munge/munge.key && chmod 400 /etc/munge/munge.key
systemctl enable --now munge >/dev/null

node=$(hostname -s)
gpus=$(nvidia-smi -L | wc -l)
cpus=$(nproc)
mem_mb=$(( $(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1024 - 4096 ))

mkdir -p /etc/slurm /var/spool/slurmctld /var/spool/slurmd /var/log/slurm
chown slurm:slurm /var/spool/slurmctld /var/log/slurm

{
  for i in $(seq 0 $((gpus - 1))); do
    echo "Name=gpu File=/dev/nvidia$i"
    echo "Name=shard Count=$SHARDS_PER_GPU File=/dev/nvidia$i"
  done
} > /etc/slurm/gres.conf

cat > /etc/slurm/slurm.conf <<EOF
# Written by infra/gpu/slurm-setup.sh.
ClusterName=ph
SlurmctldHost=$node
SlurmUser=slurm
AuthType=auth/munge
MpiDefault=none
ProctrackType=proctrack/linuxproc
TaskPlugin=task/none
ReturnToService=2
SlurmctldPidFile=/run/slurmctld.pid
SlurmdPidFile=/run/slurmd.pid
SlurmdSpoolDir=/var/spool/slurmd
StateSaveLocation=/var/spool/slurmctld
SlurmctldLogFile=/var/log/slurm/slurmctld.log
SlurmdLogFile=/var/log/slurm/slurmd.log
SchedulerType=sched/backfill
SchedulerParameters=bf_interval=2,sched_min_interval=200000
SelectType=select/cons_tres
SelectTypeParameters=CR_Core
GresTypes=gpu,shard
AccountingStorageType=accounting_storage/none
MailProg=/bin/true
JobAcctGatherType=jobacct_gather/none
NodeName=$node CPUs=$cpus RealMemory=$mem_mb Gres=gpu:$gpus,shard:$((gpus * SHARDS_PER_GPU)) State=UNKNOWN
PartitionName=gpu Nodes=ALL Default=YES MaxTime=$MAX_MINUTES State=UP
EOF

systemctl enable slurmctld slurmd >/dev/null
systemctl restart slurmctld slurmd
for _ in $(seq 20); do
  sinfo -h -o "%t" 2>/dev/null | grep -qE "^(idle|mix|alloc)" && break
  scontrol update nodename="$node" state=resume 2>/dev/null || true
  sleep 1
done
sinfo -o "%P %N %t %G"
