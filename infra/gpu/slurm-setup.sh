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
apt-get update -qq
apt-get install -y -qq --no-install-recommends slurm-wlm munge >/dev/null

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
