# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run the existing suites once per CPU allocation, keeping independent evidence."""

from contextlib import closing
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
import json
import os
import sys

from common.bench_db import BenchDB, benchmark_scope
from common.workers import _core_groups, _CPU_SYSFS, partition_cpus


@dataclass(frozen=True)
class Allocation:
    server: tuple[int, ...]
    clients: tuple[int, ...]

    def masks(self):
        return {"server": list(self.server), "clients": list(self.clients)}


# Like benchmark_scope, this is local to one invocation, including async tasks.
active: ContextVar[Allocation | None] = ContextVar("core_allocation", default=None)


def physical_cpus(sysfs=_CPU_SYSFS):
    """Choose one allowed hardware thread from each physical core."""
    if not hasattr(os, "sched_getaffinity") or not hasattr(os, "sched_setaffinity"):
        raise ValueError("Exact server core counts require Linux CPU affinity")
    groups = _core_groups(set(os.sched_getaffinity(0)), sysfs)
    if not groups:
        raise ValueError("Exact server core counts require readable Linux SMT topology")
    return tuple(min(group) for group in groups)


def allocations(counts, sysfs=_CPU_SYSFS):
    cpus = physical_cpus(sysfs)
    clients = cpus[max(counts) :]
    if not clients:
        raise ValueError(f"{len(cpus)} physical cores available. Leave at least one core for clients.")
    return [Allocation(cpus[:count], clients) for count in counts]


def run_name(base, counts, count):
    return base if count == counts[0] else f"{base} [{count} cores]"


def _reserve(store, counts, plans, amend):
    """Copy the original snapshot, never the editable next-run settings."""
    db = store._connection
    parent = store.name
    marker = store.core_series_marker(parent)
    with store.transaction():
        for count, plan in zip(counts, plans):
            name = run_name(parent, counts, count)
            if name != parent:
                row = db.execute("SELECT schedule FROM benchmarks WHERE name=?", (name,)).fetchone()
                if row is None:
                    db.execute(
                        "INSERT INTO benchmarks SELECT ?, created_at, ? FROM benchmarks WHERE name=?", (name, marker, parent)
                    )
                    db.execute(
                        "INSERT INTO benchmark_config SELECT ?, suite, option, kind, value "
                        "FROM benchmark_config WHERE name=?",
                        (name, parent),
                    )
                elif row[0] != marker:
                    raise ValueError(f"Run {name!r} already exists outside this sweep")
            saved = db.execute("SELECT value FROM metadata WHERE name=? AND suite=?", (name, store.suite)).fetchone()
            if saved:
                if not amend:
                    raise ValueError(f"Run {name!r} already contains data. Use --amend or choose a new name.")
                if json.loads(saved[0]).get("cpu_affinity") != plan.masks():
                    raise ValueError(f"CPU allocation changed for {name!r}. Start a new named run.")


def per_allocation(suite):
    """Wrap the shared CLI and scheduler entry point, outside each suite's search."""

    def decorate(measure):
        @wraps(measure)
        def sample(db, num_samples, amend=False, skip_failed=False):
            with closing(BenchDB(db, suite)) as store:
                uniform, varying = store.get_config(suite)
                counts = varying.get("server_cores", ["auto"])
                if counts == ["auto"]:
                    return measure(db, num_samples, amend, skip_failed)
                if uniform.get("cpu_allocation") == "singlecore" and counts != [1]:
                    raise ValueError("Use cpu_allocation split before selecting multiple server cores")
                if counts == ["split"]:
                    server, clients = partition_cpus(os.cpu_count() or 1)
                    plans = [Allocation(tuple(sorted(server)), tuple(sorted(clients)))]
                else:
                    plans = allocations(counts)
                if not store._use_snapshot:
                    if amend:
                        raise ValueError("Resume core sweeps with --name and the original run name")
                    names = set(store.benchmark_names())
                    n = 1
                    while f"scaling-{n}" in names:
                        n += 1
                    store.name = f"scaling-{n}"
                    store.create_benchmark(store.name)
                _reserve(store, counts, plans, amend)
                base = store.name
            status = 0
            for count, plan in zip(counts, plans):
                name = run_name(base, counts, count)
                print(f":: {name}  {plan.masks()}", file=sys.stderr)
                token = active.set(plan)
                try:
                    with benchmark_scope(name):
                        code = measure(db, num_samples, amend, skip_failed)
                    if code in (130, -2):
                        return 130
                    status = status or code
                finally:
                    active.reset(token)
            return status

        return sample

    return decorate
