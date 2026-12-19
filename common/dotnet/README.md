# .NET workers

From the repository root, run `python -m bench.build --dotnet`.
The bootstrap supports Linux x64/arm64 and installs SDK 10.0.405 and runtime
10.0.16 locally. OPC Foundation UA-.NETStandard 2.0.4 comes from the official
nuget.org packages. SDK archives and package versions are pinned in
`toolchain.json`, `Directory.Packages.props`, and `locks/` (with content
hashes); restores run in locked mode and builds use Release configuration.
Both the benchmark and subscription servers register `AsyncCustomNodeManager`
instances through the SDK's asynchronous factory interface.

Each SDK version installs under `deps/dotnet/<version>/` so existing checkouts
can upgrade by rerunning the build. The NuGet cache and CLI state stay under
ignored `deps/` directories.
Linux requires the usual .NET native libraries, including OpenSSL, ICU, zlib,
libstdc++, and Kerberos. Sampling never restores packages or downloads tools.

Select `ua-dotnet` in server suites or `client:server` throughput pairs after
building. Worker preflight checks source, dependency, and artifact fingerprints;
rerun the build after changing them. Saved runs require compatible provenance
when amended.

Encrypted throughput uses Basic256Sha256 SignAndEncrypt, explicit peer trust,
and certificate URI/domain validation. The throughput profile allows 64 MiB
messages and arrays through 4k; server-limit profiles retain SDK defaults.
Managed heap limits reserve 25% of the worker memory share for native/runtime
use and do not guarantee a total RSS bound. Workers use Server GC; JIT uses
runtime defaults.

The throughput runner sizes `MaxQueuedRequestCount` to twice the largest selected
aggregate pipeline (clients × outstanding requests per client) plus the three
slots UA-.NETStandard 2.0 reserves for bootstrap, reconnect, and control work,
with a minimum of the SDK default of 200. A queue sized exactly to the pipeline
rejected requests during the single-core warmup; the extra capacity leaves room
for transient admission and SDK setup/control work. Client pipeline depth and
measured service counts stay at the configured workload.

The effective limit is recorded in both `ua_dotnet.throughput_capacity` and
`ua_dotnet_diagnostics.max_queued_request_count`. Amendment rejects a changed or
unrecorded queue policy for existing .NET samples. The `server_limits` profile
keeps the SDK default; throughput results describe the configured server.

After building the workers, run
`BENCH_NATIVE_LIVE=1 BENCH_DOTNET_LIVE=1 python -m pytest tests/test_native_live.py`
to exercise both .NET servers with the native clients on Linux.

Build the contract and clock test helper separately with
`deps/dotnet/10.0.405/dotnet build tests/dotnet/Benchmark.Tests.csproj -c Release -o tests/dotnet/build`.
