# GPU box

One warm Verda H100 that runs every GPU job through the forced command `run-job`. The steps were tested by hand on 3 December 2026.

The box bills from `up` until `down`: $5.508/h on-demand, $2.754/h spot, which Verda can evict without warning. At 11:32 on 3 December no single H100 was on-demand; check with `--spot` or `--type 1H200.141S.44V` (Hopper, same image, $7.184/h).

## Keys

- **Admin key:** your own key. Verda installs it for `root`, and `setup.sh` runs over it.
- **Job key:** `ssh-keygen -t ed25519 -N "" -f ph_gpu`. Its private half goes to the API as `GPU_SSH_PRIVATE_KEY`: the raw PEM in double quotes, not base64. Its public half reaches only `run-job`, as user `ph`.

## Bring it up

```bash
set -a; . ./.env; set +a          # VERDA_CLIENT_ID, VERDA_CLIENT_SECRET
uv run --with verda==1.25.0 infra/gpu/box.py up ~/.ph-gpu-box.json ~/.ssh/id_ed25519.pub
IP=$(jq -r .ip ~/.ph-gpu-box.json)
head -c 32 /dev/urandom | base64 > job.secret   # same value as the API's JOB_TOKEN_SECRET
scp infra/gpu/setup.sh infra/gpu/slurm-setup.sh infra/gpu/run-job infra/gpu/prep_tinystories.py ph_gpu.pub job.secret root@$IP:/root/
ssh root@$IP bash /root/setup.sh /root/ph_gpu.pub /root/job.secret   # about 10 min; prints the host key last
```

The last line `setup.sh` prints is the box's host key; it goes into the Boat VM's `known_hosts` as `<IP> <key>`.

## Check it

```bash
tar -cf - --files-from /dev/null | ssh -i ph_gpu ph@$IP "run smoke gpu 120 -- nvidia-smi -L"
ssh -i ph_gpu ph@$IP "fetch smoke gpu" | tar -tf -
ssh -i ph_gpu ph@$IP true          # refused with the usage line: the key reaches run-job only
```

The full readiness check is the demo through `ph gpu` from a Boat VM.

## Copy an artifact to the CPU host

```bash
python infra/gpu/collect.py $IP ph_gpu model   RUN EXP  /srv/artifacts/<run_id>/<exp_id>   # out/ via fetch
python infra/gpu/collect.py $IP ph_gpu dataset RUN NAME /srv/artifacts/<run_id>/<name>   # /data/shared via get
```

Writes `artifact.tar` and `artifact.json` (size, sha256). Refused past 500 MB (`PH_ARTIFACT_CAP_BYTES`).

## Take it down

```bash
uv run --with verda==1.25.0 infra/gpu/box.py down ~/.ph-gpu-box.json
```

This deletes the instance, its 200 GB OS volume and the admin key registered with Verda.
