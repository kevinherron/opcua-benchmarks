# SPDX-License-Identifier: AGPL-3.0-or-later
"""Linux process CPU time across all server threads, sampled outside the hot path."""

import json
import os
from pathlib import Path
import time


def worker_counts(startup):
    """Report only worker counts exposed by the SDK, distinct from process threads."""
    for line in startup:
        if line.startswith('{"node_opcua_fronts":'):
            return {"fronts": json.loads(line)["node_opcua_fronts"]["fronts"]}
        if line.startswith("benchmark server ready workers="):
            return {"workers": int(line.split("=")[1])}
    return {}


def snapshot(pid):
    if pid is None:
        return None
    try:
        # comm can contain spaces and parentheses. The remaining fields start at 3.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return time.monotonic_ns(), int(fields[11]) + int(fields[12]), int(fields[17]), fields[19]
    except (OSError, ValueError, IndexError):
        return None


def usage(pid, before, counts=None):
    after = snapshot(pid)
    if not before or not after or before[3] != after[3] or after[0] <= before[0]:
        return {}
    elapsed = (after[0] - before[0]) / 1e9
    seconds = (after[1] - before[1]) / os.sysconf("SC_CLK_TCK")
    return {
        "server_cpu": {
            "seconds": seconds,
            "wall_seconds": elapsed,
            "cores_used": seconds / elapsed,
            "threads": after[2],
            **(counts or {}),
        }
    }
