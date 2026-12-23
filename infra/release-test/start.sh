#!/usr/bin/env bash
# Starts the production stack from the steps of the README, with random secrets,
# and waits until http://localhost can answer questions.
set -euo pipefail
cd "$(dirname "$0")/../.."

if [ -e .env ]; then
  echo "This script writes the root .env, and there is one already: move it away first." >&2
  exit 1
fi
password=$(openssl rand -hex 24)
(
  umask 077
  cat > .env <<EOF
SECRET_KEY=$(openssl rand -hex 32)
NEXTAUTH_SECRET=$(openssl rand -hex 32)
POSTGRES_PASSWORD=$password
DATABASE_URL=postgresql+psycopg2://bitcoin_academy:$password@postgres:5432/bitcoin_academy
EOF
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
