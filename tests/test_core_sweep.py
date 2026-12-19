# SPDX-License-Identifier: AGPL-3.0-or-later
"""Core planning, snapshot isolation, timing evidence and cross-run comparisons."""

from contextlib import closing
import json
import os

import pytest

from bench.scaling import collect, metrics, write_report
from common import core_sweep as sweep, server_cpu
from common.bench_db import BenchDB, benchmark_scope
from common.options import SERVER_CORES
from common.suites import SUITE_OPTIONS
from subscription.options import cases


def topology(root, monkeypatch):
    # Sparse affinity, two sockets, SMT siblings numbered out of order.
    for cpu in (0, 1, 2, 3, 8, 9, 10, 11):
        path = root / f"cpu{cpu}" / "topology"
        path.mkdir(parents=True)
        path.joinpath("thread_siblings_list").write_text(f"{cpu % 8},{cpu % 8 + 8}")
    monkeypatch.setattr(os, "sched_getaffinity", lambda _: {0, 1, 3, 8, 9, 10, 11}, raising=False)
    monkeypatch.setattr(os, "sched_setaffinity", lambda *_: None, raising=False)


def test_fixed_clients_and_one_cpu_per_core(tmp_path, monkeypatch):
    topology(tmp_path, monkeypatch)
    plans = sweep.allocations([1, 2, 3], tmp_path)
    assert [p.server for p in plans] == [(0,), (0, 1), (0, 1, 3)]
    assert {p.clients for p in plans} == {(10,)}
    with pytest.raises(ValueError, match="Leave"):
        sweep.allocations([4], tmp_path)
    with pytest.raises(ValueError, match="topology"):
        sweep.allocations([1], tmp_path / "missing")


@pytest.mark.parametrize("bad", [[], [0], [-1], [1, 1], [1, "split"], [True], [1.5], 2, ["3"]])
def test_core_option(bad):
    with pytest.raises(ValueError):
        SERVER_CORES.coerce(json.dumps(bad))
    assert SERVER_CORES.coerce("[4, 1, 2]") == [1, 2, 4]
    for suite in ("throughput", "server_limits", "server_capacity", "subscription"):
        assert SUITE_OPTIONS[suite]["server_cores"].default == ["auto"]


def test_legacy_subscription_cases_do_not_gain_an_extra_axis(tmp_path):
    with closing(BenchDB(tmp_path / "legacy.db", "subscription")) as store:
        for name, option in SUITE_OPTIONS["subscription"].items():
            if name != "server_cores":
                store.set_config("subscription", name, json.dumps(option.default))
        old = cases(*store.get_config("subscription"))
        store.set_config("subscription", "server_cores", "[1,2]")
        assert old == cases(*store.get_config("subscription"))


def test_snapshot_resume_and_comparison(tmp_path, monkeypatch):
    path = tmp_path / "results.db"
    monkeypatch.setattr(sweep, "physical_cpus", lambda _: (0, 1, 2, 3))
    with closing(BenchDB(path, "throughput")) as store:
        store.set_config("throughput", "server_cores", "[1,2]")
        store.create_benchmark("trial")
        store.set_config("throughput", "server_cores", "[1,3]")
    calls = []

    @sweep.per_allocation("throughput")
    def measure(db, count, amend, skip_failed):
        plan = sweep.active.get()
        with closing(BenchDB(db, "throughput")) as store:
            assert store.get_config("throughput", "server_cores") == [1, 2]
            calls.append((store.name, plan.clients))
            store.metadata["cpu_affinity"] = plan.masks()
            cfg = dict(pair="open62541:open62541", clients=2, mode="async", payload="scalar", security="None", operation="read")
            store.write_result(cfg, dict(config_key=cfg, stats=dict(median_ops_per_second=count * len(plan.server)), runs=[]))
        return 0

    with benchmark_scope("trial"):
        assert measure(path, 100, False, False) == 0
        assert calls == [("trial", (2, 3)), ("trial [2 cores]", (2, 3))]
        assert sweep.active.get() is None
        assert measure(path, 100, True, False) == 0
        monkeypatch.setattr(sweep, "physical_cpus", lambda _: (0, 1, 2, 4))
        with pytest.raises(ValueError, match="allocation changed"):
            measure(path, 100, True, False)
        assert len(calls) == 4
    page = write_report(path, "trial").read_text()
    assert "2.00×" in page and "100.0%" in page
    assert collect(path, "trial", "throughput")[2] == {1: [0], 2: [0, 1]}


def test_child_name_collision_and_cleanup(tmp_path, monkeypatch):
    path = tmp_path / "results.db"
    monkeypatch.setattr(sweep, "physical_cpus", lambda _: (0, 1, 2))
    with closing(BenchDB(path, "subscription")) as store:
        store.set_config("subscription", "server_cores", "[1,2]")
        store.create_benchmark("trial")
        store.create_benchmark("trial [2 cores]")
    with benchmark_scope("trial"), pytest.raises(ValueError, match="outside this sweep"):
        sweep.per_allocation("subscription")(lambda *_: pytest.fail("overwrote a run"))(path, 1)
    assert sweep.active.get() is None


def test_telemetry_and_ratios(monkeypatch):
    monkeypatch.setattr(server_cpu, "snapshot", lambda _: (2_000_000_000, 250, 12, "7"))
    monkeypatch.setattr(os, "sysconf", lambda _: 100)
    cpu = server_cpu.usage(1, (1_000_000_000, 100, 8, "7"))["server_cpu"]
    assert cpu["cores_used"] == 1.5 and cpu["threads"] == 12
    assert not server_cpu.usage(1, (1, 2, 3, "8"))
    assert server_cpu.worker_counts(['{"node_opcua_fronts":{"fronts":3}}']) == {"fronts": 3}
    assert server_cpu.worker_counts(["benchmark server ready workers=4"]) == {"workers": 4}
    assert metrics(300, 100, 4) == (75, 3, 0.75)
    assert metrics(300, None, 4) == (75, None, None)
    assert metrics(0, 0, 1) == (0, None, None)


def test_restart_resets_only_owned_runs_and_selected_suites(tmp_path, monkeypatch):
    path = tmp_path / "restart.db"
    monkeypatch.setattr(sweep, "physical_cpus", lambda _: (0, 1, 2, 3))
    with closing(BenchDB(path, "throughput")) as store:
        store.set_config("throughput", "server_cores", "[1,2]")
        store.create_benchmark("trial")
        store.create_benchmark("trial [3 cores]")
    with benchmark_scope("trial"):
        assert sweep.per_allocation("throughput")(lambda *_: 0)(path, 1) == 0
    for name in ("trial", "trial [2 cores]", "trial [3 cores]"):
        for suite in ("throughput", "subscription"):
            with closing(BenchDB(path, suite, name=name)) as store:
                store.write_result({"test": 1}, {"config_key": {"test": 1}})
    with closing(BenchDB(path, "")) as store:
        store.restart_suites("trial", {"throughput"}, {})
    for name in ("trial", "trial [2 cores]", "trial [3 cores]"):
        with closing(BenchDB(path, "throughput", name=name)) as store:
            assert bool(store.results) == (name == "trial [3 cores]")
        with closing(BenchDB(path, "subscription", name=name)) as store:
            assert store.results
    with closing(BenchDB(path, "")) as store:
        store.restart_benchmark("trial")
        assert set(store.benchmark_names()) == {"trial", "trial [3 cores]"}


@pytest.mark.skipif(os.environ.get("BENCH_NATIVE_LIVE") != "1", reason="opt-in native loopback checks")
def test_multicore_preset_live(tmp_path):
    import multicore_server_bench as preset

    cpus = sweep.physical_cpus()
    if len(cpus) < 3:
        pytest.skip("requires three physical cores")
    path = tmp_path / "scale.db"
    assert preset.main([str(path), "--cores", "1", "2", "--servers", "open62541", "--quick", "--skip-build"]) == 0
    for suite in preset.REPEATS:
        counts, clients, masks, warnings, rows = collect(path, preset.NAME, suite)
        assert not warnings
        assert counts == [1, 2] and clients == list(cpus[2:])
        assert masks == {1: list(cpus[:1]), 2: list(cpus[:2])}
        assert rows and all(set(points) == {1, 2} for points in rows.values())
    assert path.with_suffix(".scaling.html").read_text().count("<h2>") == 4


def test_preset_keeps_editable_settings_and_reports_short_samples(tmp_path, monkeypatch):
    import multicore_server_bench as preset

    path = tmp_path / "short.db"
    monkeypatch.setattr(sweep, "physical_cpus", lambda *_: (0, 1, 2))
    with closing(BenchDB(path, "throughput")) as store:
        store.set_config("throughput", "clients", "[11]")
    preset.configure(path, [1, 2], ["open62541"], ["throughput"], True)
    with closing(BenchDB(path, "throughput")) as store:
        assert store.get_config("throughput", "clients") == [11]
    with closing(BenchDB(path, "throughput", name=preset.NAME)) as store:
        assert store.get_config("throughput", "clients") == [2]
        store.metadata["cpu_affinity"] = dict(server=[0], clients=[2])
        store.save_metadata(progress=True)
    warnings = []
    report = write_report(path, preset.NAME, warnings=warnings)
    assert len(warnings) == 2
    assert "incomplete" in report.read_text() and "no measurements" in report.read_text()
