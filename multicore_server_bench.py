#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run the standard workloads with a fixed client CPU set and a one-core baseline."""

import argparse
from contextlib import closing
from datetime import date
import importlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from common.bench_db import BenchDB, benchmark_scope
from common.core_sweep import allocations, physical_cpus
from common.suites import SUITE_OPTIONS
from singlecore_server_bench import CONFIG, RESULTS, SAMPLES, SERVERS, run

NAME = "multicore-server"
REPEATS = {"throughput": SAMPLES, "server_limits": 7, "server_capacity": 3, "subscription": 1}
ALL_SERVERS = [*SERVERS, "node-opcua-fronts"]
FLAGS = {
    "node-opcua": "--node",
    "node-opcua-fronts": "--node-opcua-fronts",
    "ua-dotnet": "--dotnet",
    "gopcua": "--gopcua",
    "milo": "--milo",
    "s2opc": "--s2opc",
    "async-opcua": "--async-opcua",
}


def settings(servers, quick):
    workloads = {
        "throughput": {**CONFIG["throughput"], "cpu_allocation": "split", "pair": [f"open62541:{sdk}" for sdk in servers]},
        "subscription": {**CONFIG["subscription"], "implementation": servers},
        "server_limits": {"implementation": servers},
        "server_capacity": {"implementation": servers},
    }
    if quick:
        workloads["throughput"].update(
            samples=1, clients=[2], max_outstanding=8, iterations=2000, warmup=100, security=["None"]
        )
        workloads["subscription"].update(search="adaptive", items_start=4, items_max=4, sampling_ms=[10], publishing_ms=[100])
        workloads["server_limits"].update(
            min_clients=1, max_clients=1, min_outstanding=4, max_outstanding=4, step_seconds=1, settle_seconds=0
        )
        workloads["server_capacity"].update(
            start_outstanding=4, max_outstanding=4, max_clients=1, probe_ms=500, confirm_ms=1000, warmup_ms=250
        )
    return workloads


def configure(db, cores, servers, suites, quick):
    if not cores or min(cores) != 1 or len(set(cores)) != len(cores) or len(cores) < 2:
        raise ValueError("Select 1 and at least one larger core count, without duplicates")
    allocations(cores)
    db.parent.mkdir(parents=True, exist_ok=True)
    workloads = settings(servers, quick)
    repeats = {s: 1 if quick and s == "throughput" else REPEATS[s] for s in suites}
    with closing(BenchDB(db, "", name=NAME)) as store, store.transaction():
        if NAME in store.benchmark_names():
            raise ValueError("This database already has a multicore run. Use --continue or a new database.")
        store.create_benchmark(NAME, {"multicore": {"servers": servers, "repeats": repeats, "quick": quick}})
        for suite in suites:
            values = dict(workloads[suite], server_cores=cores)
            for key, option in SUITE_OPTIONS[suite].items():
                store.set_config(suite, key, json.dumps(values.get(key, option.default)))


def measure(db, skip_build):
    with closing(BenchDB(db, "")) as store:
        row = store._connection.execute("SELECT schedule FROM benchmarks WHERE name=?", (NAME,)).fetchone()
        if not row or "multicore" not in (json.loads(row[0] or "null") or {}):
            raise ValueError("No multicore preset in this database")
        preset = json.loads(row[0])["multicore"]
    if not skip_build:
        selected = set(preset["servers"])
        if "node-opcua-fronts" in selected:
            selected.add("node-opcua")
        run("bench.build", *(flag for sdk, flag in FLAGS.items() if sdk in selected))
    status = 0
    with benchmark_scope(NAME):
        for suite, count in preset["repeats"].items():
            print(f"\n{suite} · {db}", flush=True)
            module = importlib.import_module(f"bench.{suite}")
            code = module.cmd_sample(db, count, True, False)
            if code in (130, -2):
                return 130
            status = status or code
    return status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", nargs="?", type=Path)
    parser.add_argument(
        "--cores",
        type=int,
        nargs="+",
        help="total server cores including main and worker threads (default: 1 2 4 8, limited by available cores)",
    )
    parser.add_argument("--servers", choices=ALL_SERVERS, nargs="+")
    parser.add_argument("--suites", choices=list(REPEATS), nargs="+")
    parser.add_argument("--quick", action="store_true", help="short functional checks at bounded loads")
    parser.add_argument("--skip-build", action="store_true", help="use already built workers")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--continue", dest="resume", action="store_true")
    mode.add_argument("--report-only", "--plot", action="store_true")
    args = parser.parse_args(argv)
    if (args.resume or args.report_only) and (args.quick or args.cores or args.servers or args.suites):
        parser.error("Resume and report modes use saved settings")
    try:
        db = args.database or RESULTS / f"bench-{NAME}-{date.today()}.db"
        if args.resume or args.report_only:
            if not args.database:
                db = max(RESULTS.glob(f"bench-{NAME}-*.db"), key=lambda p: p.stat().st_mtime, default=None)
            if not db or not db.is_file():
                raise ValueError("No saved multicore database found")
        else:
            available = len(physical_cpus())
            cores = args.cores or [n for n in (1, 2, 4, 8) if n < available]
            servers = list(dict.fromkeys(args.servers or ALL_SERVERS))
            configure(db, sorted(cores), servers, args.suites or list(REPEATS), args.quick)
        previous = os.environ.get("BENCH_SAMPLE_TIMEOUT")
        try:
            os.environ.setdefault("BENCH_SAMPLE_TIMEOUT", "600")
            status = 0 if args.report_only else measure(db, args.skip_build)
        finally:
            if previous is None:
                os.environ.pop("BENCH_SAMPLE_TIMEOUT", None)
        from bench.scaling import write_report

        warnings = []
        print(f"Scaling report: {write_report(db, NAME, warnings=warnings)}")
        for warning in warnings:
            print(warning, file=sys.stderr)
        return status or int(bool(warnings) and not args.report_only)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted. Use --continue to resume.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
