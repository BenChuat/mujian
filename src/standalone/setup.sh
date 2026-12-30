#!/bin/sh
# All paths are relative to this checkout. No global Docker changes.
set -eu
cd "$(dirname "$0")/.."
umask 077
if [ ! -e .env ]; then cp .env.example .env; fi
case "${1:-up}" in
    init) echo 'Edit .env, then run sh standalone/setup.sh'; exit 0 ;;
    up) docker compose build web && docker compose build converter ;;
    offline) docker compose config -q ;;
    *) echo 'Usage: sh standalone/setup.sh [init|up|offline]' >&2; exit 2 ;;
esac
docker compose up -d --no-build --pull never --wait --wait-timeout 180
address=$(docker compose port web 8000 2>/dev/null || :)
if [ -n "$address" ]; then
    printf 'Open http://%s/ locally or use your HTTPS reverse proxy.\n' "$address"
else
    printf 'Open the HTTPS site configured on your reverse proxy.\n'
fi
echo 'One-time setup code or installation status:'
docker compose exec -T web python -m standalone.launch code
