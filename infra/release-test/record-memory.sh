#!/usr/bin/env bash
# Adds a line per service and half a minute to the file $1, until it is stopped (sizes in MB).
# "anon" is the memory of the processes; "file" is cache that the kernel frees when it needs to.
mkdir -p "$(dirname "$1")"
exec >> "$1" 2>&1
cd "$(dirname "$0")/../.."
printf 'time\tservice\tcurrent\tanon\tfile\tshmem\tslab\ttimes_at_limit\tkilled\n'
while true; do
  for service in api arq-worker qvac; do
    # No line while the outage tests keep a container stopped.
    docker compose -f infra/docker-compose.yml exec -T "$service" sh -c \
      'cd /sys/fs/cgroup && echo "current $(cat memory.current)" && cat memory.stat memory.events' 2>/dev/null |
      awk -v OFS='\t' -v time="$(date -u +%H:%M:%S)" -v service="$service" '
        { value[$1] = $2 }
        function mb(name) { return int(value[name] / 1048576) }
        END {
          if (NR) print time, service, mb("current"), mb("anon"), mb("file"), mb("shmem"), mb("slab"), value["max"], value["oom_kill"]
        }'
  done
  sleep 30
done
