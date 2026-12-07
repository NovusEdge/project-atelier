#!/bin/bash
# Prepares a GPU box for atelier jobs: Verda's image 24.04.cuda13.4.docker, or any Ubuntu 24.04
# machine with an NVIDIA driver and Docker with the NVIDIA container toolkit. Run as root with
# this folder's files beside it. Safe to re-run; on a box whose cache volume was filled before,
# it pulls, builds and downloads nothing. Each stage prints the seconds since the start.
#   setup.sh PH_PUBKEY_FILE [JOB_SECRET_FILE]
#   setup.sh --format-cache DEVICE    once, for a new empty volume: makes it the cache volume
# JOB_SECRET_FILE holds the HMAC secret the API signs job tokens with (JOB_TOKEN_SECRET); without it
# run-job refuses every job and fetch.
set -euo pipefail

LABEL=atelier-cache
here=$(dirname "$(readlink -f "$0")")
stage() { echo "[${SECONDS}s] $*"; }

if [ "${1:-}" = --format-cache ]; then
  # Only blkid's exit 2, "found nothing", is empty. 0 is a filesystem or partition table, 8 is
  # several signatures, 4 and the rest are errors: none of those is ever formatted. Over ssh there
  # is no tty, so mkfs.ext4 asks nothing of its own.
  blkid -p "$2" >/dev/null 2>&1 && found=0 || found=$?
  if [ "$found" -ne 2 ]; then
    echo "$2 already holds data or cannot be probed (blkid exit $found); it is not formatted" >&2
    exit 2
  fi
  mkfs.ext4 -q -L "$LABEL" "$2"
  echo "$2 is now the cache volume ($LABEL)"
  exit 0
fi

pubkey=$(cat "$1")
secret_file=${2:-}
for f in run-job jobtoken.py slurm-setup.sh doctor.py images.py images.json; do
  [ -f "$here/$f" ] || { echo "$f must sit next to setup.sh" >&2; exit 2; }
done

# The cache volume carries /data and Docker's and containerd's stores from one instance to the next.
# Docker 29 keeps images in containerd's store, which Docker's data-root does not move, so both
# stores are bind-mounted. /data is a bind mount of its own, so a job given /data never reaches
# the stores. Without the volume the caches fill the OS disk and leave with it.
if [ -e "/dev/disk/by-label/$LABEL" ]; then
  mkdir -p /mnt/cache
  mountpoint -q /mnt/cache || mount "LABEL=$LABEL" /mnt/cache
  resize2fs "/dev/disk/by-label/$LABEL" >/dev/null 2>&1 || true  # takes up a volume grown since
  if ! mountpoint -q /data; then
    systemctl stop docker.socket docker.service containerd.service
    for d in docker containerd; do
      mkdir -p "/mnt/cache/$d" "/var/lib/$d"
      mount --bind "/mnt/cache/$d" "/var/lib/$d"
    done
    mkdir -p /mnt/cache/data /data
    mount --bind /mnt/cache/data /data
    systemctl start containerd.service docker.service
  fi
  stage "cache volume mounted"
else
  echo "no volume labelled $LABEL: the caches go on the OS disk" >&2
fi

nvidia-smi --query-gpu=name,driver_version --format=csv,noheader
# A job runs as root in a container that mounts /data, so it can swap one of these directories for
# a symlink, and the chown below would follow it onto the host. Nothing the box runs as root is
# kept under /data: Slurm's packages sit beside it on the cache volume (slurm-setup.sh).
for d in hf tmp exp shared cache uv .used-tokens; do
  [ -L "/data/$d" ] && rm -f "/data/$d"
  mkdir -p "/data/$d"
done
mkdir -p /opt/ph
# collect_step copies a run's outputs when the run ends; two weeks later they only fill the volume.
find /data/exp -mindepth 2 -maxdepth 2 -mtime +14 -exec rm -rf {} +
# A job token lives an hour at most, so a used-token mark older than two days guards nothing.
find /data/.used-tokens -type f -mtime +2 -delete 2>/dev/null || true
find /data/tmp -mindepth 1 -delete
# run-job sizes jobs from this: GPUs per node, 4 shares each. One node here.
nvidia-smi -L | wc -l > /opt/ph/gpu_count
echo 1 > /opt/ph/nodes
bash "$here/slurm-setup.sh"
stage "slurm ready"

rm -rf /opt/ph/images
cp -r "$here/images" /opt/ph/images
install -m 644 "$here/images.json" /opt/ph/images.json
install -m 755 "$here/images.py" "$here/doctor.py" "$here/run-job" "$here/jobtoken.py" /opt/ph/
python3 /opt/ph/images.py ensure
stage "images ready"
torch=$(python3 /opt/ph/images.py tags | python3 -c 'import json, sys; print(json.load(sys.stdin)["torch"])')

# The models and datasets of images.json, so a job downloads nothing. A cached one costs one request.
docker run --rm -v /data/hf:/data/hf -v /opt/ph/images.json:/images.json:ro -e HF_HOME=/data/hf "$torch" python -c '
import json
from huggingface_hub import snapshot_download
m = json.load(open("/images.json"))
for repo in m["models"]:
    snapshot_download(repo)
for repo in m["datasets"]:
    snapshot_download(repo, repo_type="dataset")'
stage "models and datasets ready"
# Demo data, opt-in: the `arch` template's corpus, 300k TinyStories as GPT-2 tokens (a few minutes, once).
if [ "${PH_PREP_TINYSTORIES:-0}" = 1 ]; then
  docker run --rm -v /data:/data -v "$here/prep_tinystories.py:/prep.py:ro" -e HF_HOME=/data/hf \
    -e HF_DATASETS_CACHE=/data/hf/datasets "$torch" python /prep.py /data/cache/tinystories 300000
fi

id ph >/dev/null 2>&1 || useradd -m -s /bin/bash ph
# useradd leaves the password as "!", which sshd treats as a locked account and refuses even with a valid key
# when UsePAM is off; "*" matches no password but is not locked.
usermod -p '*' -aG docker ph
# run-job runs as ph: it unpacks into /data/exp, marks used job tokens in /data/.used-tokens, and submits through srun. The job containers run as root.
chown -h ph /data/exp /data/shared /data/uv /data/.used-tokens
chmod 755 /data/cache
install -d -m 755 -o ph -g ph /run/ph
if [ -n "$secret_file" ]; then
  install -m 400 -o ph -g ph "$secret_file" /opt/ph/job.secret
else
  echo "no job secret given: run-job refuses every job and fetch" >&2
fi
install -d -m 700 -o ph -g ph /home/ph/.ssh
echo "command=\"/opt/ph/run-job\",no-port-forwarding,no-pty,no-agent-forwarding $pubkey" > /home/ph/.ssh/authorized_keys
chown ph:ph /home/ph/.ssh/authorized_keys
chmod 600 /home/ph/.ssh/authorized_keys

echo "Host key, for a known_hosts line as <IP> <key>:"
cat /etc/ssh/ssh_host_ed25519_key.pub
stage "doctor"
exec runuser -u ph -- python3 /opt/ph/doctor.py
