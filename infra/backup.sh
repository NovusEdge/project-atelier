#!/bin/sh
# A dump of the node's and the registry's databases and an archive of its bundle folders, from
# root's crontab on the host (infra/README.md). Each file is kept on the host for seven days and
# copied to Cloudflare R2.
# R2_ENV (default /etc/atelier/r2.env, mode 600) sets R2_ACCOUNT_ID, R2_BUCKET, R2_ACCESS_KEY_ID
# and R2_SECRET_ACCESS_KEY, for a key that may reach that one bucket only.
# A failed step does not stop the others, so one R2 outage still leaves the local files, and a
# missing R2 file or variable skips the uploads only. A failure prints "backup failed" at the end,
# which the crontab line sends to the log, and exits non-zero. Old files are pruned only when all
# of tonight's local files were written, so a week of failures never deletes the last good ones.
set -u
cd "$(dirname "$0")"
dir="${BACKUP_DIR:-/srv/backups}"
runs="${RUNS_DIR:-/srv/runs}"
r2_env="${R2_ENV:-/etc/atelier/r2.env}"
day="$(date -u +%F)"
failed=0
local_failed=0
mkdir -p "$dir"
for db in atelier atelier_registry; do
	file="$dir/$db-$day.dump"
	if docker compose -f compose.yaml exec -T db pg_dump -U atelier -Fc "$db" >"$file.part"; then
		mv "$file.part" "$file"
	else
		rm -f "$file.part"
		local_failed=1
		failed=1
	fi
done
# Published bundle folders are not in the databases: a reopened folder loses its licence and
# node DID, and re-attestation compares the CID of the bundle.json that was published.
archive="$dir/runs-$day.tar.gz"
if tar -czf "$archive.part" -C "$(dirname "$runs")" "$(basename "$runs")"; then
	mv "$archive.part" "$archive"
else
	rm -f "$archive.part"
	local_failed=1
	failed=1
fi
[ -r "$r2_env" ] && . "$r2_env"
if [ -z "${R2_ACCOUNT_ID:-}" ] || [ -z "${R2_BUCKET:-}" ] ||
	[ -z "${R2_ACCESS_KEY_ID:-}" ] || [ -z "${R2_SECRET_ACCESS_KEY:-}" ]; then
	echo "R2 settings missing from $r2_env: nothing uploaded" >&2
	failed=1
else
	for name in "atelier-$day.dump" "atelier_registry-$day.dump" "runs-$day.tar.gz"; do
		[ -f "$dir/$name" ] || continue
		# curl signs the request itself (SigV4), so the host needs no S3 client. The key goes in
		# on stdin because an argument shows in ps.
		printf 'user = "%s:%s"\n' "$R2_ACCESS_KEY_ID" "$R2_SECRET_ACCESS_KEY" |
			curl -K - --fail --silent --show-error --retry 3 --aws-sigv4 "aws:amz:auto:s3" \
				--upload-file "$dir/$name" \
				"https://$R2_ACCOUNT_ID.r2.cloudflarestorage.com/$R2_BUCKET/$name" || failed=1
	done
fi
[ "$local_failed" = 0 ] &&
	find "$dir" \( -name '*.dump' -o -name '*.tar.gz' -o -name '*.part' \) -mtime +6 -delete
[ "$failed" = 0 ] || echo "backup failed on $day" >&2
exit "$failed"
