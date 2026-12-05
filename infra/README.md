# CPU host

One Verda CPU instance with Docker runs Postgres, the API and Caddy from `compose.yaml` under the `deploy` profile. The GPU box is separate; see `gpu/README.md`.

## Settings

`api/.env` holds the API's keys, as on a laptop. Copy it to the host next to the repo. Compose overrides `DATABASE_URL` and `PUBLIC_BASE_URL`.

`infra/.env` holds the host's own three values. Keep the hash in single quotes, because Compose would otherwise read its `$` signs as variables:

```sh
SITE_ADDRESS=203-0-113-7.sslip.io      # the host's IP with dashes
BASIC_AUTH_USER=atelier
BASIC_AUTH_HASH='<output of: docker run --rm caddy:2 caddy hash-password -p <password>>'
```

The sslip.io name resolves to the IP inside it, so no DNS change is needed. Ports 80 and 443 must be open: Caddy needs port 80 to get its certificate.

## Deploy

```sh
DOCKER_HOST=ssh://root@<ip> docker compose -f infra/compose.yaml --profile deploy up -d --build
```

This builds the API image on the host and restarts only what changed. Caddy is the exception: its Caddyfile is a single-file bind mount, so a copied-over Caddyfile leaves the running container on the old file, and compose does not count it as a change. After changing the Caddyfile, run:

```sh
DOCKER_HOST=ssh://root@<ip> docker compose -f infra/compose.yaml --profile deploy restart caddy
```

The web build goes to `/srv/web` on the host:

```sh
pnpm build && rsync -a --delete dist/ root@<ip>:/srv/web/
```
