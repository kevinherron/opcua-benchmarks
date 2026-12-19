# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build a standalone comparison from saved numeric server_cores sweeps."""

import argparse
from collections import defaultdict
from contextlib import closing
from html import escape
import json
from pathlib import Path
import sqlite3
from statistics import median

from common.bench_db import BenchDB
from common.core_sweep import run_name

SUITES = {
    "throughput": ("Throughput", "Median service calls/s at each workload"),
    "server_limits": ("Server limits", "Median successful calls/s at each load"),
    "server_capacity": ("Server capacity", "Highest confirmed requests/s at the winning load"),
    "subscription": ("Subscriptions", "Largest passing monitored-item count"),
}


def metrics(rate, baseline, count):
    speedup = rate / baseline if rate is not None and baseline else None
    return (rate / count if rate is not None else None, speedup, speedup / count if speedup is not None else None)


def telemetry(runs):
    samples = [run["server_cpu"] for run in runs if run.get("server_cpu")]
    if not samples:
        return None, None, "—"
    workers = "—"
    for key in ("fronts", "workers"):
        if key in samples[-1]:
            count = samples[-1][key]
            workers = f"{count} {key[:-1] if count == 1 else key}"
    return median(r["cores_used"] for r in samples), max(r["threads"] for r in samples), workers


def observations(store):
    rows = list(store.results.values())
    if store.suite == "server_capacity":
        for sdk, result in store.stored_metadata.get("capacities", {}).items():
            winner = result.get("winning_configuration")
            status = result.get("status", "incomplete")
            if not winner:
                yield sdk, None, None, [], status, False
                continue
            probes = [
                row["observation"]
                for row in rows
                if row["config_key"]["implementation"] == sdk
                and row["config_key"]["phase"] == "confirmation"
                and row["observation"]["healthy"]
                and all(row["config_key"][k] == v for k, v in winner.items())
            ]
            if not probes:
                yield sdk, None, None, [], "missing confirmation", False
                continue
            best = max(probes, key=lambda p: p["requests_per_second"])
            note = f'{status} · {winner["clients"]} clients × {winner["outstanding"]}'
            yield sdk, result["capacity_requests_per_second"], best["p99_ms"], [best], note, True
    elif store.suite == "subscription":
        for result in store.stored_metadata.get("capacities", []):
            case = result["case"]
            label = f'{case["implementation"]} · {case["measurement"]} · ' f'{case["sampling_ms"]}/{case["publishing_ms"]} ms'
            items = result.get("passing_items")
            matches = [r["observation"] for r in rows if r["key"] == dict(case, items=items)]
            note = result.get("error") or result.get("note") or ("lower bound" if result.get("at_least") else "passing items")
            yield label, items, None, matches, note, bool(items and not result.get("at_least") and not result.get("error"))
    else:
        for row in rows:
            key, stats = row["config_key"], row["stats"]
            if store.suite == "throughput":
                label = (
                    f'{key["pair"]} · {key["operation"]}/{key["mode"]} · {key["payload"]} · '
                    f'{key["security"]} · {key["clients"]} clients'
                )
            else:
                label = f'{key["implementation"]} · {key["clients"]} clients × {key["outstanding"]}'
            failed = row.get("verdict", {}).get("failed")
            yield (
                label,
                stats.get("median_ops_per_second"),
                stats.get("median_p99_latency_ms"),
                row["runs"],
                "limit exceeded" if failed else "",
                not failed,
            )


def collect(db, base, suite):
    with closing(BenchDB(db, suite, name=base)) as root:
        _, axes = root.get_config(suite)
        counts = axes.get("server_cores", [])
        if not counts or type(counts[0]) is not int:
            return None
        marker = root.core_series_marker(base)
    rows = defaultdict(dict)
    masks, warnings = {}, []
    clients = None
    for count in counts:
        name = run_name(base, counts, count)
        with closing(BenchDB(db, suite, name=name)) as store:
            if name != base:
                row = store._connection.execute("SELECT schedule FROM benchmarks WHERE name=?", (name,)).fetchone()
                if row and row[0] != marker:
                    raise ValueError(f"Unrelated benchmark named {name!r}")
            meta = store.stored_metadata
            mask = meta.get("cpu_affinity")
            if not mask:
                warnings.append(f"{name} has no measurements")
                continue
            if len(mask["server"]) != count or (clients is not None and clients != mask["clients"]):
                raise ValueError(f"Inconsistent CPU masks for {name} in {suite}")
            clients = mask["clients"]
            masks[count] = mask["server"]
            complete = meta.get("complete", not meta.get("partial", False))
            if suite in ("throughput", "server_limits"):
                target = store.get_config(suite)[0].get("samples") or 0
                results = store.results
                complete &= bool(results) and all(len(row["runs"]) >= target for row in results.values())
            if not complete or store.failures:
                warnings.append(f"{name} incomplete · {len(store.failures)} recorded failures")
            for label, rate, p99, runs, note, comparable in observations(store):
                rows[label][count] = (rate, p99, *telemetry(runs), note, comparable and complete)
    if not masks:
        return None
    return counts, clients, masks, warnings, rows


def fmt(value, spec=",.1f"):
    return "—" if value is None else format(value, spec)


def section(suite, data):
    counts, clients, masks, warnings, rows = data
    title, unit = SUITES[suite]
    lines = [
        f"<section><h2>{title}</h2><p>{unit}</p>",
        f"<p>Client CPUs {escape(str(clients))} · Server CPUs " + escape(" / ".join(map(str, masks.values()))) + "</p>",
    ]
    lines.extend(f'<p class="warning">{escape(w)}</p>' for w in warnings)
    lines.append("""<div><table><thead><tr><th>Workload</th><th>Cores</th><th>Result</th><th>Per core</th>
<th>Speedup</th><th>Efficiency</th><th>CPU used¹</th><th>Threads</th><th>Pool</th><th>p99 ms</th>
<th>Notes</th></tr></thead><tbody>""")
    for label, points in sorted(rows.items()):
        baseline = points[1][0] if 1 in points and points[1][-1] else None
        for i, count in enumerate(counts):
            rate, p99, cpu, threads, pool, note, valid = points.get(count, (None, None, None, None, "—", "missing", False))
            per_core, speedup, efficiency = metrics(rate, baseline if valid else None, count)
            factor = "—" if speedup is None else f"{speedup:.2f}×"
            bar = min(100, 100 * (efficiency or 0))
            lines.append('<tr class="first">' if i == 0 else "<tr>")
            if not i:
                lines.append(f'<th rowspan="{len(counts)}">{escape(label)}</th>')
            lines.append(f"""<td>{count}</td><td>{fmt(rate)}</td><td>{fmt(per_core)}</td><td>{factor}</td>
<td style="--pct:{bar:.1f}%">{fmt(efficiency, '.1%')}</td><td>{fmt(cpu, '.2f')}</td>
<td>{fmt(threads, 'd')}</td><td>{escape(pool)}</td><td>{fmt(p99, '.3f')}</td><td>{escape(note)}</td></tr>""")
    return "\n".join(lines) + "</tbody></table></div></section>"


def write_report(db, base, output=None, *, warnings=None):
    if not db.is_file():
        raise ValueError(f"Database not found: {db}")
    sections = []
    for suite in SUITES:
        if data := collect(db, base, suite):
            sections.append(section(suite, data))
            if warnings is not None:
                warnings.extend(f"{suite} · {message}" for message in data[3])
    if not sections:
        raise ValueError(f"No numeric server_cores results for {base!r}")
    output = output or db.with_suffix(".scaling.html")
    if output.resolve() == db.resolve():
        raise ValueError("Choose an HTML output separate from the database")
    page = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>OPC UA · Core scaling</title>
<style>
body{font:15px system-ui;color:#172c42;background:#f4f7fa;margin:4vw}h1{font-size:2.2rem}
section{margin:2rem 0;padding:1.2rem;background:white;border-radius:12px}
h2{margin:0}p{line-height:1.5;color:#465b71}div{overflow:auto}table{width:100%;border-collapse:collapse}
th,td{text-align:right;font-size:14px;padding:.65rem;white-space:nowrap;font-variant-numeric:tabular-nums}
th:first-child,td:last-child{text-align:left;white-space:normal}tbody th{max-width:23em}
thead{background:#19344d;color:white}.first{border-top:1px solid #d5dfe6}
td[style]{background:linear-gradient(to right,#c0efdc var(--pct),transparent var(--pct))}
.warning{color:#973709;font-weight:600}
</style><main><h1>OPC UA · Core scaling</h1>"""
    page += f"<strong>{escape(base)} · {escape(db.name)}</strong>"
    page += """<p>Cores is the total CPU allocation shared by the server's main thread, workers and runtime helpers.
Clients have a separate CPU allocation. Speedup compares each result with one core. Efficiency divides that speedup by the number of cores.
A dash marks unavailable metrics or comparisons without a usable baseline. Subscription bounds are excluded from ratios.</p>"""
    page += "".join(sections)
    page += """<p>¹ Average CPU cores consumed by the server process over the observed workload window,
including synchronization and draining. CPU time has clock-tick precision. The Threads column includes all OS threads observed at
sample end, including runtime helpers. Pool shows reported Tokio workers or Node front threads when available.
For repeated samples CPU and latency are medians, threads are the highest observed count.
Capacity shows the winning confirmation probe. Subscription labels give sampling/publishing intervals.</p></main></html>"""
    output.write_text(page, encoding="utf-8")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--name", required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        print(write_report(args.database, args.name, args.output))
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
