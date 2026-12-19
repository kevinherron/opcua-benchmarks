# OPC UA benchmarks

Compare OPC UA server throughput, latency, capacity and subscriptions across SDKs.

[![Scalar Read throughput for ten OPC UA server variants with ten open62541 clients on 1, 2, 4 and 8 server cores](docs/throughput-scaling.png)](docs/throughput-scaling.svg)

*Example results under Linux x86-64 emulation on Apple silicon. Each bar shows
the median of seven samples. The 8-core column uses only the second run.*

[Full-size SVG](docs/throughput-scaling.svg) · [Raw samples (CSV)](docs/throughput-samples.csv) · [Throughput methodology](throughput/README.md#workload)

<details>
<summary>Reproduce the throughput comparison</summary>

Ten open62541 clients each issued 100 warmup reads followed by 2,000 timed
asynchronous reads of one Int32, with up to eight requests in flight per
client and no encryption. One sample covers 20,000 calls across all clients.
The server's main thread, workers and runtime helpers shared the indicated
core budget. A dagger (†) and gray bars mark servers that processed requests
on a single thread in this setup. Background threads can still use other cores.

The measurements used [revision `8b43a89`](https://github.com/o6-automation/opcua-benchmarks/tree/8b43a89a32fd1a043eb606666b0208ed46bcd199)
in an Ubuntu 24.04 amd64 container on Docker Desktop with 18 virtual CPUs,
about 8 GB of memory, Python 3.12.3 and GCC 13.3.0. The guest exposed one
hardware thread per core. The server used the first 1, 2, 4 or 8 CPUs.
The clients shared CPUs 8–17 throughout. On another host, adjust the
`taskset` list to select 18 distinct physical cores with readable Linux
CPU topology. Expect different rates on other hardware or native Linux.

The SDKs were open62541 `bb547bb0`, o6 3.1.2, asyncua 2.2.0, node-opcua
2.196.0 (both variants), OPC Foundation UA-.NETStandard 2.0.4 (.NET SDK
10.0.405), Eclipse Milo 1.2.0, gopcua 0.9.5, S2OPC 1.7.4 and async-opcua
0.20.0. See the [server notes](common/SDK_SERVERS.md#server-behavior)
for the differences between the two Node variants.

Start in a fresh clone. These setup commands target Ubuntu 24.04.

```sh
sudo apt-get update
sudo apt-get install git build-essential cmake libssl-dev python3-venv python3-dev \
  ca-certificates curl unzip xz-utils pkg-config libclang-dev libxml2-dev \
  libexpat1-dev libmbedtls-dev zlib1g-dev patch util-linux libicu74 libkrb5-3
git checkout --detach 8b43a89a32fd1a043eb606666b0208ed46bcd199
git submodule update --init --recursive
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m bench.build --node --node-opcua-fronts --dotnet --milo --gopcua --s2opc --async-opcua
```

Use a new database. Include 8 cores in the initial sweep so the client CPU set
stays the same when repeating just the 8-core measurement.

```sh
python -m bench.throughput new throughput.db
python -m bench.throughput config throughput.db pair \
  open62541:open62541 open62541:o6-python open62541:asyncua \
  open62541:node-opcua open62541:ua-dotnet open62541:milo open62541:gopcua \
  open62541:s2opc open62541:async-opcua open62541:node-opcua-fronts
python -m bench.throughput config throughput.db operation read
python -m bench.throughput config throughput.db mode async
python -m bench.throughput config throughput.db payload scalar
python -m bench.throughput config throughput.db security None
python -m bench.throughput config throughput.db clients 10
python -m bench.throughput config throughput.db max_outstanding 8
python -m bench.throughput config throughput.db warmup 100
python -m bench.throughput config throughput.db iterations 2000
python -m bench.throughput config throughput.db server_cores 1 2 4 8
export BENCH_SAMPLE_TIMEOUT=600
taskset -c 0-17 python -m bench.throughput sample 7 throughput.db --name multicore-server

python -m bench.throughput config throughput.db server_cores 8
taskset -c 0-17 python -m bench.throughput sample 7 throughput.db --name eight-core-repeat
```

The original sweep resumed with `--amend` after standard node-opcua hit
the memory limit. The second 8-core run used a fresh container and the
same source versions. The rebuilt open62541 server and Milo JAR differed
in file hash. Only the second 8-core run appears in the figure and CSV.

To print the plotted medians in thousands of calls per second, select the
four named runs below. The percentage columns compare the unrounded
8-core median with the 4-core and 1-core medians, respectively.

```sh
python - <<'PY'
import json
import sqlite3
from statistics import median

db = sqlite3.connect("file:throughput.db?mode=ro", uri=True)
names = ["multicore-server", "multicore-server [2 cores]",
         "multicore-server [4 cores]", "eight-core-repeat"]
rates = {}
for name in names:
    query = "SELECT config_key, value FROM results WHERE suite='throughput' AND name=?"
    for config, value in db.execute(query, (name,)):
        server = json.loads(config)["pair"].split(":")[1]
        samples = json.loads(value)["runs"]
        assert len(samples) == 7, (server, name)
        rates.setdefault(server, {})[name] = median(r["ops_per_second"] for r in samples)
assert len(rates) == 10
print("Server", "1 core", "2 cores", "4 cores", "8 cores", "8 vs 4", "8 vs 1", sep="\t")
for server, row in sorted(rates.items(), key=lambda item: -item[1][names[-1]]):
    values = [row[name] for name in names]
    print(server, *(f"{v / 1000:.1f}" for v in values),
          *(f"{values[-1] / base - 1:+.1%}" for base in (values[2], values[0])), sep="\t")
PY
```

</details>

## Benchmark suites

Benchmarks for open62541, o6\Python, asyncua, OPC Foundation UA-.NETStandard,
node-opcua, and Eclipse Milo, plus the S2OPC, gopcua and async-opcua (Rust) servers.
Configuration, measurements, and HTML reports are stored in SQLite.

| Suite | Measures |
| --- | --- |
| [throughput](throughput/README.md) | Read/write throughput across client/server pairings, payload sizes, and security policies |
| [server_limits](server_limits/README.md) | Throughput and latency as client count and pipeline depth increase |
| [server_capacity](server_capacity/README.md) | Adaptive search for scalar Read server capacity |
| [subscription](subscription/README.md) | Application counter progress and monitored-item capacity |

## Setup

Use Linux with Python 3.11–3.14, Git, a C compiler, CMake 3.21+, and OpenSSL
development headers (`build-essential cmake libssl-dev python3-venv` on Debian/Ubuntu).
Run these commands from the repository root:

```sh
git submodule update --init --recursive
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m bench.build
```

Optional workers have local, pinned toolchains for Linux x64/arm64:

```sh
python -m bench.build --node     # Node.js and node-opcua
python -m bench.build --dotnet   # .NET and OPC Foundation workers
python -m bench.build --milo     # Eclipse Milo (x64 only)
python -m bench.build --gopcua   # gopcua (x64 only)
python -m bench.build --s2opc    # S2OPC (x64 only)
python -m bench.build --async-opcua  # async-opcua with pinned Rust (x64 only)
```

To test a specific upstream S2OPC commit, use
[`--s2opc-commit SHA`](common/SDK_SERVERS.md#testing-an-s2opc-commit).

The flags can be combined. Setup downloads dependencies; sampling uses the
installed artifacts. See [Node](common/node/README.md),
[.NET](common/dotnet/README.md) and [server-only SDKs](common/SDK_SERVERS.md)
for details. Use `--rebuild` for a clean build
and `--verbose` for compiler output.

The native workers use the pinned open62541 source with fatal-only logging
(`UA_LOGLEVEL=600`). Measurements record its commit, compiler, build options,
generated configuration and binary hashes. Rebuild with `python -m bench.build`
after updating sources; changed native workers require a new named run.

## Run

```sh
python -m bench bench.db                 # create settings and open the scheduler
python -m bench.throughput new bench.db  # configure a single suite without the UI
python -m bench.throughput config bench.db pair open62541:open62541
python -m bench.throughput sample 3 bench.db --name first-run
python -m bench.show bench.db --name first-run
```

`config <db> --help` lists each suite's settings. Narrow the matrix before
sampling: defaults can take a long time, and server-capacity and subscription
defaults include the optional Node and .NET workers.

Use `sample ... --name <name> --amend` to continue a saved run. Keep its measurement
settings consistent. Reports are stored in the database and served on localhost;
`--build-only` generates them without starting the server. `bench.show --force`
refreshes cached reports. Stop serving with Ctrl-C.

Benchmarks use local port 4840 and can saturate CPUs and memory. Run on an idle
machine and keep setup, hardware, and configuration consistent when comparing
results. These workloads measure specific operations, not overall SDK quality.

The pip-installed o6 evaluation package enforces its own runtime limit per
process. Longer cases may fail or remain incomplete. This repository does not
extend that limit.

## Multicore server benchmark

Use the same workers and measurements at several physical core counts.
Run a short Linux check with at least three available physical cores:

```sh
python multicore_server_bench.py smoke.db --cores 1 2 --servers open62541 --quick
```

For a full comparison across all four suites and all server SDKs on Linux x86-64:

```sh
python multicore_server_bench.py scaling.db --cores 1 2 4 8
python multicore_server_bench.py scaling.db --continue
python multicore_server_bench.py scaling.db --report-only
```

The first command requires at least nine physical cores. Without `--cores`,
the preset uses the entries from 1, 2, 4 and 8 that leave at least one core
for clients. Use `--suites throughput subscription` or
`--servers open62541 ua-dotnet` to narrow a new run. Use `--skip-build` with prebuilt workers.
The preset reuses the single-core Read and subscription workloads and adds the
normal server-limits and server-capacity searches. It includes both Node variants.
The callback workload stays opt-in through the throughput CLI. The quick preset
bounds the workloads for functional testing. Avoid using it for performance claims.

### CPU placement and saved runs

All four suite CLIs accept the same `server_cores` setting. For example:

```sh
python -m bench.throughput new example.db
python -m bench.throughput config example.db server_cores 1 2 4
python -m bench.throughput sample 3 example.db --name scale
python -m bench.scaling example.db --name scale
python -m bench.show example.db --name 'scale [2 cores]'
```

A numeric sweep picks one allowed logical CPU per physical core using Linux
SMT topology. With eight cores and a 1, 2, 4 sweep, the server uses the first
one, two or four cores. The clients always share the last four. The remaining
cores stay unused by both sides. Restrict the Python process with `taskset`
to select a smaller CPU pool. Server and client processes inherit their masks
before the SDK starts. The count is the **total server CPU budget**. With
`--cores 1 4`, the main thread, workers and runtime helpers all share one core
in the first run and four in the second. There is no extra CPU for the main
thread. CPU usage sums time across all threads in that server process.
Thread pools retain the SDK defaults. Node fronts
still honors `O6_NODE_FRONTS`. Client count and pipeline depth are separate
workload settings.

The default `auto` preserves the usual suite policy. Subscriptions use one
server CPU and one client CPU. Throughput honors its existing `cpu_allocation`
setting. Throughput in split mode, server limits and server capacity divide
physical cores between the two sides, keeping allowed SMT siblings together.
Without topology they split logical CPUs by number. An explicit `server_cores
split` requests this half-machine policy even for subscriptions. Exact counts
require readable topology. Leave throughput's `cpu_allocation` at `split`
for a numeric sweep.

The smallest count uses the original run name. Further counts get names such
as `scale [2 cores]` in the same database. Each has its own observations,
CPU masks and normal suite reports. Resume through the original name with
`--amend`. The preset uses `multicore-server` and `--continue`. Changed CPU
assignments require a new run. Numeric subscription sweeps resume their
saved cases and limits, ignoring edits to the next run's settings.
Keep machine, workloads and SDK versions fixed.

The standalone `*.scaling.html` report shows each suite's result, result per
allocated core, speedup over one core, parallel efficiency, CPU consumption,
observed process threads, reported worker counts where available, and p99
latency for the two suites that collect latency histograms. Efficiency is
speedup divided by allocated cores. Comparisons require a usable one-core
baseline. A subscription search that reaches its item cap gives a lower
bound. Server CPU usage is the change in Linux process CPU time divided by
wall time around each workload, including synchronization and drain overhead.
Clock-tick resolution makes very short measurements noisy.

## Singlecore Server Benchmark

The script compares server SDKs in two scenarios:

- **Reads:** Across the configured SDKs, ten native
  clients keep 100 scalar Read requests in flight each, without encryption and
  with Basic256Sha256, to load the server and compare throughput and encryption
  overhead.
- **Subscriptions:** A linear sweep of monitored items uses 10 ms and 100 ms
  sampling with 1,000 ms publishing. Client-side progress shows how capacity
  changes with sampling frequency across the configured SDKs.

Servers are pinned to one logical CPU, with clients on separate physical cores.
The preset requires Linux and at least two available physical cores. Saved runs
from before single-core pinning was enforced can still be plotted; start a new
database to measure with the corrected CPU allocation.

Start a fresh run or continue the latest saved run:

```sh
python singlecore_server_bench.py
python singlecore_server_bench.py --continue
```

Edit the settings at the top of the script to adjust the preset. It builds the
workers and saves results and reports to
`results/bench-singlecore-server-<YYYY-MM-DD>.db`. A normal run clears the
previous results; `--continue` keeps completed measurements and resumes with
the saved settings, including across dates.
An optional database path selects another file for running, continuing, or plotting.
The preset collects seven throughput repetitions. Its collection timeout is ten
minutes for slower encrypted SDKs; `BENCH_SAMPLE_TIMEOUT` overrides this limit
in seconds without changing the measured workload. Other throughput runs default
to 120 seconds.

Create the throughput and 10 ms / 100 ms subscription plots from saved results:

```sh
python singlecore_server_bench.py --plot
python singlecore_server_bench.py results/bench-singlecore-server-2026-10-12.db --plot
```

Without a database argument, `--plot` uses today's database. PNGs are saved in
`<database-name>.plots/` beside it; plotting does not run benchmarks or clear results.
Throughput bars and labels show the mean, with ticks at ±1 sample standard
deviation (n−1 denominator). SDKs are ordered by mean unencrypted throughput;
missing policy measurements are labelled "No result".
Subscription plots use a logarithmic x-axis for both sampling periods.
The top panels rank servers from highest to lowest passing load, above the missed-percentage curves.

## Contributing

Shared regression tests run with `python -m pytest tests` after installing
`pytest`. Build the native workers first, then use
`BENCH_NATIVE_LIVE=1 python -m pytest tests/test_native_live.py` for live checks
across all four suites, including encrypted throughput and subscription clocks.
After building Milo with `python -m bench.build --milo`, run
`BENCH_MILO_LIVE=1 python -m pytest tests/test_milo_throughput.py` to check
plaintext and encrypted reads, Python callbacks, and 4K reads under a 256 MiB
client heap limit.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the DCO sign-off requirement and
additional contributor license grant to o6 Automation GmbH.

## License

Copyright (c) 2026 o6 Automation GmbH (Author: Daniel Opitz)

Licensed under the [GNU Affero General Public License, version 3 or later](LICENSE)
(`AGPL-3.0-or-later`). Third-party dependencies retain their own licenses.

## Extensions

The harness supports additional benchmark suites and build steps through
[common.extensions](common/extensions.py), with shared configuration, scheduling,
result storage, and reporting.
