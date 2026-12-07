# GPU box

One Verda GPU instance runs every GPU job, through the forced command `run-job`. With `GPU_BOX_COMMAND` set, the API creates it when an approved plan has GPU time and deletes it after `GPU_IDLE_MINUTES` (15) without a job. Its caches live on one volume that outlives every instance: Docker's and containerd's image stores, the Hugging Face cache, the uv cache, prepared data and run outputs.

The instance bills from `up` to `down`, about $5.6 an hour for an H100. The volume bills $0.20 per GiB a month for as long as it exists, attached or not. Verda bills a shut-down instance too, which is why "off" means deleted.

Stopping a track does not cancel its GPU job: the job runs to its token's timeout, and its outputs are not collected.

`box.py` is the only file that knows Verda. The rest runs on any Ubuntu 24.04 machine with an NVIDIA driver (580 or newer) and Docker with the NVIDIA container toolkit; on such a machine, leave `GPU_BOX_COMMAND` empty, run `setup.sh` once and set `GPU_HOST`.

## Keys

```bash
mkdir -p ~/.atelier-gpu && chmod 700 ~/.atelier-gpu
ssh-keygen -q -t ed25519 -N "" -C atelier-gpu-admin -f ~/.atelier-gpu/admin   # root on a new box
ssh-keygen -q -t ed25519 -N "" -C atelier-gpu-ph -f ~/.atelier-gpu/ph         # run-job only, as user ph
```

The admin key's private half goes to the API as `GPU_ADMIN_SSH_PRIVATE_KEY`, the ph key's as `GPU_SSH_PRIVATE_KEY`: the raw PEM in double quotes, not base64.

## Once: the admin key and the cache volume

```bash
set -a; . api/.env; set +a          # VERDA_CLIENT_ID, VERDA_CLIENT_SECRET
BOX="uv run --with verda==1.25.0 infra/gpu/box.py"
$BOX list                           # atelier-gpu-* instances, the cache volume, which types are in stock where
$BOX init ~/.atelier-gpu/admin.pub --location FIN-03 --size 150
```

A box can start only where the volume is. Pick the location where `list` shows the most types in stock. The first box formats the volume, after `lsblk` on it has shown which device is the empty one:

```bash
ssh root@$IP bash /root/atelier-gpu/setup.sh --format-cache /dev/vdb
```

`--format-cache` refuses a device that holds a filesystem or a partition table.

## By hand

```bash
$BOX up atelier-gpu-manual                     # prints {"id", "host", ...}
IP=<host>
# ~/.atelier-gpu/job.secret holds JOB_TOKEN_SECRET from api/.env.
tar -C infra/gpu -cf - setup.sh slurm-setup.sh run-job jobtoken.py doctor.py images.py images.json images prep_tinystories.py \
  -C ~/.atelier-gpu ph.pub job.secret | ssh -i ~/.atelier-gpu/admin root@$IP 'mkdir -p /root/atelier-gpu && tar -xf - -C /root/atelier-gpu'
ssh -i ~/.atelier-gpu/admin root@$IP bash /root/atelier-gpu/setup.sh /root/atelier-gpu/ph.pub /root/atelier-gpu/job.secret
$BOX down atelier-gpu-manual                   # deletes the instance and its OS disk; keeps the volume
```

`setup.sh` prints how many seconds each stage took and ends with `doctor`'s verdict. On an empty volume it pulls Halo (14.6 GB compressed), builds the torch image and downloads the models; on a filled one it does none of that.

## Check it

```bash
ssh -i ~/.atelier-gpu/ph ph@$IP doctor        # {"passed": true, ...} or the problems
ssh -i ~/.atelier-gpu/ph ph@$IP status        # {"jobs": 0, "idle_seconds": ...}
TOKEN=$(cd api && uv run python -c 'from app import jobtokens; print(jobtokens.job("smoke", "T1", "gpu", "J1", 1, 1, 120))')
tar -cf - --files-from /dev/null | ssh -i ~/.atelier-gpu/ph ph@$IP "job $TOKEN -- nvidia-smi -L"
ssh -i ~/.atelier-gpu/ph ph@$IP true          # refused with the usage line: the key reaches run-job only
```

## Grow the volume

```bash
uv run --with verda==1.25.0 python -c 'import os; from verda import VerdaClient
v = VerdaClient(os.environ["VERDA_CLIENT_ID"], os.environ["VERDA_CLIENT_SECRET"])
vol = next(x for x in v.volumes.get() if x.name == "atelier-gpu-cache"); v.volumes.increase_size(vol.id, 200)'
```

The next box's `setup.sh` grows the filesystem to match.

## Copy an artifact to the CPU host

```bash
PH_FETCH_TOKEN=$(cd api && uv run python -c 'from app import jobtokens; print(jobtokens.fetch("RUN", "EXP"))') python infra/gpu/collect.py $IP ~/.atelier-gpu/ph model RUN EXP /srv/artifacts/<run_id>/<exp_id>   # out/ via fetch
PH_FETCH_TOKEN=$(cd api && uv run python -c 'from app import jobtokens; print(jobtokens.data("RUN", "NAME", "get"))') python infra/gpu/collect.py $IP ~/.atelier-gpu/ph dataset RUN NAME /srv/artifacts/<run_id>/<name>   # /data/shared via get
```

`queue`, `status` and `doctor` still run on the key alone and print other runs' job names.

Writes `artifact.tar` and `artifact.json` (size, sha256). Refused past 500 MB (`PH_ARTIFACT_CAP_BYTES`).
