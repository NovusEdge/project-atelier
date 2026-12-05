#!/bin/bash
# Prepares a box from Verda image 24.04.cuda13.4.docker for atelier GPU jobs.
# Run as root with run-job next to this script. Safe to re-run.
#   setup.sh PH_PUBKEY_FILE [JOB_SECRET_FILE]
# JOB_SECRET_FILE holds the HMAC secret the API signs job tokens with (JOB_TOKEN_SECRET); without it
# only the single-track `run` verb works and every `job` is refused.
set -euo pipefail

IMAGE=halo:hopper-1.3.0
SOURCE=public.ecr.aws/whitecircle/halo:hopper-1.3.0
here=$(dirname "$(readlink -f "$0")")
pubkey=$(cat "$1")
secret_file=${2:-}
[ -f "$here/run-job" ] && [ -f "$here/slurm-setup.sh" ] || { echo "run-job and slurm-setup.sh must sit next to setup.sh" >&2; exit 2; }

nvidia-smi --query-gpu=name,driver_version --format=csv,noheader
mkdir -p /data/hf /data/tmp /data/exp /data/shared /data/cache /opt/ph
# run-job sizes jobs from this: GPUs per node, 4 shares each. One node here.
nvidia-smi -L | wc -l > /opt/ph/gpu_count
echo 1 > /opt/ph/nodes
# Slurm queues and places every job (one node, each GPU as 4 shards).
bash "$here/slurm-setup.sh"

# 5-6 minutes on a fresh box: 14.6 GB compressed, 47 GB on disk.
docker image inspect "$IMAGE" >/dev/null 2>&1 || { docker pull -q "$SOURCE" && docker tag "$SOURCE" "$IMAGE"; }

# The demo's model and dataset, so a job downloads nothing.
docker run --rm -v /data:/data -e HF_HOME=/data/hf -e HF_DATASETS_CACHE=/data/hf/datasets "$IMAGE" python -c '
from datasets import load_dataset
from huggingface_hub import snapshot_download
snapshot_download("Qwen/Qwen3-0.6B")
load_dataset("fancyzhx/ag_news")'
# Demo data, opt-in: the `arch` template's corpus, 300k TinyStories as GPT-2 tokens (a few minutes, once).
if [ "${PH_PREP_TINYSTORIES:-0}" = 1 ]; then
  docker run --rm -v /data:/data -v "$here/prep_tinystories.py:/prep.py:ro" -e HF_HOME=/data/hf \
    -e HF_DATASETS_CACHE=/data/hf/datasets "$IMAGE" python /prep.py /data/cache/tinystories 300000
fi

id ph >/dev/null 2>&1 || useradd -m -s /bin/bash ph
# useradd leaves the password as "!", which sshd treats as a locked account and refuses even with a valid key
# when UsePAM is off; "*" matches no password but is not locked.
usermod -p '*' -aG docker ph
install -m 755 "$here/run-job" /opt/ph/run-job
# run-job runs as ph: it unpacks into /data/exp and submits through srun. The job containers run as root.
chown ph /data/exp /data/shared
chmod 755 /data/cache
if [ -n "$secret_file" ]; then
  install -m 400 -o ph -g ph "$secret_file" /opt/ph/job.secret
else
  echo "no job secret given: the job verb stays disabled" >&2
fi
install -d -m 700 -o ph -g ph /home/ph/.ssh
echo "command=\"/opt/ph/run-job\",no-port-forwarding,no-pty,no-agent-forwarding $pubkey" > /home/ph/.ssh/authorized_keys
chown ph:ph /home/ph/.ssh/authorized_keys
chmod 600 /home/ph/.ssh/authorized_keys

docker run --rm --gpus all "$IMAGE" nvidia-smi -L
echo "Ready. Host key for the Boat VM's known_hosts:"
cat /etc/ssh/ssh_host_ed25519_key.pub
