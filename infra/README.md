# Infrastructure

The machines [Atelier](../README.md) runs on, as compose files and scripts. There are three kinds, and [the design](https://atelier.tngl.sh/docs/design/) says why they are split.

| Machine | Runs | Guide |
|---|---|---|
| The CPU host | Postgres, the node's API, the registry, Tap and Caddy, under Docker Compose | This page |
| The GPU box | Every GPU job, through one forced SSH command | [The GPU box](gpu/README.md) |
| A sandbox VM | One workspace container for each track of a run, from a saved snapshot | [The sandbox image](sandbox/README.md) |

A laptop needs none of this beyond `just db`, which starts the Postgres of [the compose file](compose.yaml) alone.

The GPU box's scripts have tests: `uvx pytest -q infra/gpu` from the repository root. The compose files have none of their own. One of [the API's tests](../api/tests/test_owner.py) holds [the Caddyfile](Caddyfile) to the API: the routes Caddy passes without a login must be the ones the API exempts from the owner login, so a new route that a workspace calls goes in both.

## The host

One Verda CPU instance runs everything but the GPU box: Postgres, the node's API and Caddy from [`compose.yaml`](compose.yaml) under the `deploy` profile, and the registry and Tap from [`network.yaml`](network.yaml) under the `network` profile.

Caddy serves two sites. `SITE_ADDRESS` is the node ([`Caddyfile`](Caddyfile)): the routes a run's VM calls, the owner's API, and the web build in `/srv/web`, where the projects and sessions screens live. `APPVIEW_ADDRESS` is the registry ([`registry.caddy`](registry.caddy), which the network compose file mounts), which serves the web app, the OAuth client's metadata, the mirror and its own API. Point an A record for each name at the host, and open ports 80 and 443: Caddy needs port 80 to get its certificates.

## Settings

The repository's runtime folders live on the host in `/srv/atelier` (see Deploy). `api/.env` holds the API's keys, as on a laptop ([its example](../api/.env.example) lists them); copy it to `/srv/atelier/api/.env`. Compose overrides its `DATABASE_URL`, `PUBLIC_BASE_URL`, `WEB_ORIGINS` and the node's publishing settings.

`/srv/atelier/infra/.env` holds the host's own values; [`.env.example`](.env.example) lists them. Generate the database and Tap passwords on the host, so they never travel. The API checks `OWNER_PASSWORD` itself on every route a run's VM does not call, so no login sits in Caddy. The registry's web app, which serves the publish page, may call the node only while its origin is in `WEB_ORIGINS`, and the owner's browser must hold the node's login first: open the node's own address once and sign in.

`NODE_PUBLISHERS` and `NODE_APP_PASSWORD` are set in `infra/.env` and nowhere else, and stay empty until the operator means to publish. With no publisher the publish page stops before it uploads anything; with no app password the node writes neither its own record, which it writes at start once the password is set, nor an attestation.

Compose sets `NODE_RUNS_DIR` to `/srv/runs` itself, and pins `PLC_URL` and `ALLOW_PRIVATE_NETWORK` to their public values, so a development value in a copied `api/.env` does not reach the host. Until nodes check identities, `NODE_PUBLISHERS` names no account but the owner's: every node route is behind the owner login, and a node attests by `NODE_PUBLISHERS` alone, without verifying the publisher's own token.

## Postgres

The node's role, `atelier`, has the password `POSTGRES_PASSWORD`. The registry has a role of its own, `registry`, which owns `atelier_registry`, where DBOS makes its schema. On a new `db-data` volume, [`db-init.sh`](db-init.sh) creates the role and the database and revokes `CONNECT` on the node's database from every other role. Both passwords are read on a new volume only.

On a laptop volume that `just db` made, or that predates this script, the Docker registry needs the role made once. Export `REGISTRY_DB_PASSWORD` first: the shell reads it, not `infra/.env`, and an unset value fails here instead of setting an empty password. This drops that volume's registry database:

```sh
docker compose -f infra/compose.yaml exec -T db \
  psql -v ON_ERROR_STOP=1 -v pw="${REGISTRY_DB_PASSWORD:?export it first}" -U atelier -d atelier <<'SQL'
DROP DATABASE IF EXISTS atelier_registry;
CREATE ROLE registry LOGIN PASSWORD :'pw';
CREATE DATABASE atelier_registry OWNER registry;
SQL
```

The SQL goes in on standard input, as in [`db-init.sh`](db-init.sh): psql fills in `:'pw'` there, and not in a `-c` command.

On a laptop, `just db` and the network compose files give the db service different settings, so each switch between them recreates the Postgres container and drops its connections.

A password check must not run inside the db container against `127.0.0.1`: the image trusts loopback there, so every password passes. Connect with `-h db` instead, which reaches the container's network address and meets `scram-sha-256`.

## Disks

The registry mirrors up to 20 MiB per run from any account, with no total cap. On the host the mirror is a disk of its own, mounted at `/srv/mirror` (`MIRROR_PATH`), so a full mirror stops ingest and not Postgres, which the node needs to delete an idle GPU box. Format and mount the new disk once, and make the folder that `MIRROR_PATH` names on it:

```sh
mkfs.ext4 -L atelier-mirror /dev/<the empty disk lsblk lists>
mkdir -p /srv/mirror && echo 'LABEL=atelier-mirror /srv/mirror ext4 defaults,nofail 0 2' >> /etc/fstab && mount -a
mountpoint -q /srv/mirror && mkdir /srv/mirror/data
```

Set `MIRROR_PATH=/srv/mirror/data`. The registry binds that folder and compose does not create it, so if the disk is missing at boot (`nofail` lets the host boot without it) the registry fails to start, instead of filling the system disk that Postgres lives on.

## Deploy

```sh
HOST=root@<ip>
git archive --format=tar HEAD api bundle/validate.py bundle/index.py bundle/schema harness infra \
  lexicons network verify web | ssh "$HOST" 'cd /srv && rm -rf atelier.new && mkdir atelier.new \
  && tar -x -C atelier.new && if [ -d atelier ]; then cp -p atelier/api/.env atelier.new/api/ \
  && cp -p atelier/infra/.env atelier.new/infra/ && mv atelier atelier.old; fi \
  && mv atelier.new atelier && rm -rf atelier.old'
ssh "$HOST" 'cd /srv/atelier && docker compose -f infra/compose.yaml -f infra/network.yaml \
  --profile deploy --profile network up -d --build'
```

The code goes into a fresh folder that replaces `/srv/atelier`, so a file deleted from the repository does not stay behind and reach the next image build. The first deploy has no folder to replace: copy `api/.env` and `infra/.env` into `/srv/atelier` after it. Later deploys carry both across.

This builds the images on the host and restarts only what changed. The registry reads [the list of trusted nodes](../network/README.md) once per process from its image, so a change to the list needs this run again. Caddy is the exception: its two site files are single-file bind mounts, so a new copy leaves the running container on the old file, and compose does not count it as a change. After every code update, restart it:

```sh
ssh "$HOST" 'cd /srv/atelier && docker compose -f infra/compose.yaml -f infra/network.yaml \
  --profile deploy --profile network restart caddy'
```

The web build for the node's site goes to `/srv/web`:

```sh
cd web && pnpm build && rsync -a --delete dist/ "$HOST":/srv/web/
```

## Backups

[`backup.sh`](backup.sh) dumps both databases and archives the bundle folders (`/srv/runs`) to `/srv/backups`, keeps seven days there, and copies each file to a Cloudflare R2 bucket. Make the bucket, and an API token limited to it (Object Read & Write, that bucket only), and put the four values `backup.sh` names in `/etc/atelier/r2.env`, mode 600. R2 has no write-only token level, so this is the narrowest one that can upload, and the host's key can therefore also read and delete the dumps in that bucket. A failed dump, archive or upload does not stop the other steps, and a missing `r2.env` or R2 value skips the uploads only; `backup.sh` then ends with `backup failed` in the log below. Nothing is mailed, so look at `tail /var/log/atelier-backup.log` and `ls -l /srv/backups` now and then. Old files are pruned only after a night when both dumps and the archive were written. Then, from root's crontab:

```
15 3 * * * /srv/atelier/infra/backup.sh >>/var/log/atelier-backup.log 2>&1
```

A dump goes back with `pg_restore`. Stop the services that write first: the node's database holds DBOS's tables too.

```sh
cd /srv/atelier
DC='docker compose -f infra/compose.yaml -f infra/network.yaml --profile deploy --profile network'
$DC stop api registry
$DC exec -T db pg_restore -U atelier -d atelier --clean --if-exists < /srv/backups/atelier-<day>.dump
$DC exec -T db pg_restore -U atelier -d atelier_registry --clean --if-exists < /srv/backups/atelier_registry-<day>.dump
tar -xzf /srv/backups/runs-<day>.tar.gz -C /srv
$DC start api registry
```

The bundle folders go back from their archive (the `tar` line), before the services start. A published run cannot be rebuilt by opening it again: the reopened folder would lose its licence and node DID, and re-attestation compares the CID of the `bundle.json` that was published.

The rest can be rebuilt: the mirror from Tap's backfill (`REGISTRY_REBUILDING`) and Caddy's certificates by Caddy.

## The registry and Tap

Deployed on the host beside the node, at `APPVIEW_ADDRESS`.

- `APPVIEW_ADDRESS`: the registry's host name. The registry builds its OAuth client id from `PUBLIC_BASE_URL`, which compose sets to `https://$APPVIEW_ADDRESS`, and the web app builds the same id from `window.location.origin`. The OAuth client rejects a mismatch, so a deployed registry's `PUBLIC_BASE_URL` must be the site's public origin.
- `TAP_PASSWORD`: shared by Tap and the registry; Tap sends it with every webhook.
- `REGISTRY_REBUILDING`: optional, default `false`. Turn it on to rebuild a registry from Tap's backfill, and off afterwards.

The two services, and Caddy's registry site, are in [`network.yaml`](network.yaml), apart from [`compose.yaml`](compose.yaml), because compose interpolates every service in a file whether or not its profile starts. `just db` gives the deploy services' own required values placeholders for the same reason.

Block an account with a reason the registry keeps:

    docker compose -f infra/compose.yaml exec db psql -U atelier -d atelier_registry \
      -c "INSERT INTO net_blocks (did, reason, created_at) VALUES ('did:plc:...', 'spam', now())"

The trusted nodes are [a list in this repository](../network/trusted-nodes.json). Tap follows a repository only when it holds a run record, and a node's holds attestations, so the registry tells Tap to track each trusted node at every start (`TAP_URL`, default `http://tap:2480`). If Tap is down for the whole retry window the registry logs the failure; restart it.
