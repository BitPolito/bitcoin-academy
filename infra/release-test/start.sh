#!/usr/bin/env bash
# Starts the production stack from the steps of the README, with random secrets,
# and waits until http://localhost can answer questions.
set -euo pipefail
cd "$(dirname "$0")/../.."

if [ -e infra/.env ]; then
  echo "This script writes infra/.env, and there is one already: move it away first." >&2
  exit 1
fi
password=$(openssl rand -hex 24)
(
  umask 077
  # Another HTTPS port, because 443 was sometimes taken on the runner. The tests use HTTP only.
  sed -e "s|^SECRET_KEY=.*|SECRET_KEY=$(openssl rand -hex 32)|" \
    -e "s|^NEXTAUTH_SECRET=.*|NEXTAUTH_SECRET=$(openssl rand -hex 32)|" \
    -e "s|^HTTPS_PORT=.*|HTTPS_PORT=8443|" \
    -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$password|" \
    -e "s|:bitcoin_academy@|:$password@|" .env.example > infra/.env
)

start=$SECONDS
docker compose -f infra/docker-compose.yml up --build --detach
echo "Containers started after $((SECONDS - start)) s"

until curl -s http://localhost/health | grep -q '"status":"healthy"'; do
  if [ $((SECONDS - start)) -gt 3600 ]; then
    echo "The stack is not healthy after an hour: $(curl -s http://localhost/health)" >&2
    exit 1
  fi
  sleep 5
done
echo "Stack healthy after $((SECONDS - start)) s"
