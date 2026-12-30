#!/bin/sh
# Only the local Compose project. Print no credentials or user records.
set -eu
cd "$(dirname "$0")/.."
docker compose config --quiet
rc=0
for role in web queue converter; do
    if ! docker compose exec -T "$role" python -m standalone.doctor "$role"; then
        printf '检查 %s 失败，请先查看 docker compose ps。\n' "$role" >&2
        rc=1
    fi
done
exit "$rc"
