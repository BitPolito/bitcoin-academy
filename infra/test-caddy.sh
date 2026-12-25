#!/usr/bin/env bash
# Checks which service Caddy sends each path to, with fake servers for the API and the web app.
set -euo pipefail
cd "$(dirname "$0")"

image=caddy:2-alpine
cleanup() {
  docker rm -f caddy-test caddy-test-api caddy-test-web >/dev/null 2>&1 || true
  docker network rm caddy-test >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup

docker network create caddy-test >/dev/null
docker run -d --name caddy-test-api --network caddy-test --network-alias api "$image" \
  caddy respond --listen :8000 --body api >/dev/null
docker run -d --name caddy-test-web --network caddy-test --network-alias web "$image" \
  caddy respond --listen :3000 --body web >/dev/null
docker run -d --name caddy-test --network caddy-test -p 127.0.0.1:8088:80 \
  -v "$PWD/Caddyfile:/etc/caddy/Caddyfile:ro" "$image" >/dev/null

failed=0
expect() {
  local service=$1 path answer
  shift
  for path in "$@"; do
    answer=$(curl -s --retry 10 --retry-all-errors --retry-delay 1 --fail "http://127.0.0.1:8088$path" || true)
    if [ "$answer" != "$service" ]; then
      echo "$path went to '$answer', expected '$service'"
      failed=1
    fi
  done
}

expect api /api/courses /api/auth/register /api/auth/login /api/auth/refresh /api/auth/logout /api/auth/me /health
expect web / /login /api/auth/csrf /api/auth/session /api/auth/providers /api/auth/signin \
  /api/auth/signin/credentials /api/auth/callback/credentials /api/auth/signout /api/auth/error /api/auth/_log
exit $failed
