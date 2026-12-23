#!/usr/bin/env bash
# Writes the state and the logs of the containers to the folder $1, without the secrets of infra/.env.
set -uo pipefail
out=$(mkdir -p "$1" && cd "$1" && pwd)
cd "$(dirname "$0")/../.."
compose=(docker compose -f infra/docker-compose.yml)

"${compose[@]}" ps --all > "$out/containers.txt" 2>&1
docker stats --no-stream >> "$out/containers.txt" 2>&1
free -m >> "$out/containers.txt" 2>&1
sudo dmesg 2>/dev/null | grep -i "killed process" >> "$out/containers.txt"
for service in $("${compose[@]}" config --services); do
  "${compose[@]}" logs --no-color --timestamps "$service" > "$out/$service.log" 2>&1
done

while IFS='=' read -r name value || [ -n "$name" ]; do
  case $name in
    SECRET_KEY | NEXTAUTH_SECRET | POSTGRES_PASSWORD)
      value=${value#[\"\']} value=${value%[\"\']}
      # Through the environment: a secret can have characters that patterns use.
      [ -z "$value" ] || name=$name value=$value perl -pi -e 's/\Q$ENV{value}\E/[$ENV{name}]/g' "$out"/*.{log,txt}
      ;;
  esac
done < infra/.env
cat "$out/containers.txt"
