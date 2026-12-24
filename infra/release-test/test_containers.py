"""The memory limits of the Compose file are enough. Run this file last."""
import json
import subprocess

import pytest

from stack import compose

SERVICES = ["postgres", "redis", "qvac", "api", "arq-worker", "web", "caddy"]


def _read(container: str, file: str) -> str:
    command = ["docker", "exec", container, "cat", f"/sys/fs/cgroup/{file}"]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout


@pytest.mark.parametrize("service", SERVICES)
def test_no_process_was_killed_for_memory(service, note):
    container = compose("ps", "--quiet", service).strip()
    state = json.loads(subprocess.check_output(["docker", "inspect", container]))[0]
    events = dict(line.split() for line in _read(container, "memory.events").splitlines())
    peak, limit = (int(_read(container, f"memory.{name}")) // 2**20 for name in ("peak", "max"))
    note(
        f"{service}: memory peak {peak} of {limit} MB, {events['oom_kill']} processes killed, "
        f"{events['max']} times at the limit, {state['RestartCount']} restarts"
    )

    assert not state["State"]["OOMKilled"]
    assert events["oom_kill"] == "0"
