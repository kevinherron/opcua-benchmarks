# SPDX-License-Identifier: AGPL-3.0-or-later
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.
#
#    Copyright 2026 (c) Kevin Herron

"""Milo throughput client wiring, pair validation, and JVM memory-limit handling."""

from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import socket
import subprocess
from unittest.mock import Mock

import pytest

from common import sdk_workers
from common.certificates import certificate_material, secure_arguments
from common.contract import NodeCursor, SERVER_READY, configure_client
from common.workers import read_until, teardown_server
from throughput import options, run


@pytest.mark.parametrize(
    "pair",
    [
        "milo:milo",
        "milo:open62541",
        "open62541:milo",
        "milo:o6-python",
        "milo:asyncua",
        "milo:ua-dotnet",
        "milo:node-opcua",
        "milo:s2opc",
        "milo:gopcua",
        "milo:node-opcua-fronts",
        "milo:async-opcua",
    ],
)
def test_milo_pairs_are_accepted_in_throughput_options(pair):
    assert options.OPTIONS["pair"].coerce(json.dumps([pair])) == [pair]


@pytest.mark.parametrize("client", ["open62541", "o6-python", "asyncua", "ua-dotnet", "node-opcua", "milo"])
def test_python_callback_is_opt_in_for_every_client(client):
    pair = f"{client}:o6-python-callback"
    assert pair not in options.OPTIONS["pair"].default
    assert options.OPTIONS["pair"].coerce(json.dumps([pair])) == [pair]
    assert run.pair_to_tuple(pair) == (client, "o6-python-callback")


def test_o6_async_client_respects_the_requested_depth():
    client = Mock(config=object())  # o6 2.0.1 has no configurable native limit.
    configure_client(client, 32)
    with pytest.raises(RuntimeError, match="max_outstanding"):
        configure_client(client, 33)

    client.config = Mock(maxAsyncServiceCalls=32)
    configure_client(client, 64)
    assert client.config.maxAsyncServiceCalls == 64


@pytest.mark.parametrize(
    "operations,payloads",
    [
        (["write"], ["scalar"]),
        (["read", "write"], ["scalar"]),
        (["read"], ["batch:10"]),
        (["read"], ["scalar", "array:100"]),
    ],
)
def test_callback_rejects_non_scalar_read_matrices(monkeypatch, capsys, operations, payloads):
    store = Mock()
    store.get_config.return_value = {}, {
        "pair": ["open62541:open62541", "milo:o6-python-callback"],
        "operation": operations,
        "payload": payloads,
    }
    monkeypatch.setattr(run, "BenchDB", Mock(return_value=store))
    assert run.cmd_sample(Mock(database="unused")) == 1
    assert "o6-python-callback requires operation read and payload scalar" in capsys.readouterr().err


@pytest.mark.parametrize(
    "pair", ["s2opc:milo", "gopcua:milo", "async-opcua:milo", "o6-python-callback:milo", "o6-python:asyncua"]
)
def test_server_only_clients_and_excluded_pairs_remain_rejected(pair):
    with pytest.raises(ValueError):
        options.OPTIONS["pair"].coerce(json.dumps([pair]))


def test_milo_client_command_and_heap_sizing():
    unbounded = sdk_workers.client_command("milo")
    assert Path(unbounded[0]) == sdk_workers.JAVA
    assert unbounded[-1] == "o6.benchmark.BenchmarkClient"
    assert not any(arg.startswith("-Xmx") for arg in unbounded)
    assert sdk_workers.is_managed_heap_command(unbounded)

    bounded = sdk_workers.client_command("milo", memory_bytes=4 * 1024**3)
    assert any(arg.startswith("-Xmx") for arg in bounded)
    assert bounded[-1] == "o6.benchmark.BenchmarkClient"

    with pytest.raises(ValueError, match="does not provide a client worker"):
        sdk_workers.client_command("s2opc")


def test_throughput_client_command_routes_milo():
    secure = ["--security", "Basic256Sha256", "--certificate", "c", "--private-key", "k", "--trust-certificate", "t"]
    command = run.client_command("milo", Path("unused"), secure, memory_bytes=2 * 1024**3)
    assert Path(command[0]) == sdk_workers.JAVA
    assert "o6.benchmark.BenchmarkClient" in command
    assert command[-len(secure) :] == secure


def test_run_sample_skips_rlimit_as_for_milo_client(monkeypatch):
    limits_seen = []

    def fake_child_limits(memory_bytes, oom_score_adj):
        limits_seen.append((memory_bytes, oom_score_adj))
        return None

    process = Mock(stdin=io.StringIO(), stdout=io.StringIO(), returncode=0)
    process.poll.return_value = 0
    process.communicate.return_value = (json.dumps(dict(start_ns=100, end_ns=300, operations=10)), None)
    monkeypatch.setattr(run, "child_limits", fake_child_limits)
    monkeypatch.setattr(run.subprocess, "Popen", Mock(return_value=process))
    monkeypatch.setattr(run, "read_until", lambda *_: [])

    milo_cmd = sdk_workers.client_command("milo", memory_bytes=2 * 1024**3)
    run.run_sample(milo_cmd, "async", "read", 1, 10, 1, 16, run.Payload(1, 1, ()), memory_bytes=2 * 1024**3)
    assert limits_seen == [(0, run.CLIENT_OOM_SCORE_ADJ)]


def test_milo_toolchain_pin_matches_pom():
    pom = (sdk_workers.ROOT / "common/milo/pom.xml").read_text()
    assert "<milo.version>1.2.0-RC4</milo.version>" in pom
    assert "<artifactId>milo-sdk-client</artifactId>" in pom
    assert sdk_workers.PINS["milo"]["sdk"].endswith("1.2.0-RC4")


def test_self_signed_application_certificates_set_key_cert_sign_without_ca(tmp_path):
    from cryptography import x509

    material = certificate_material(tmp_path)
    for role in ("client", "server"):
        cert = x509.load_der_x509_certificate(Path(material[f"{role}_cert"]).read_bytes())
        assert cert.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign is True
        assert cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False


milo_live = pytest.mark.skipif(os.environ.get("BENCH_MILO_LIVE") != "1", reason="requires python -m bench.build --milo")


@contextmanager
def _live_server(command, env):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    server = subprocess.Popen(
        command + ["--port", str(port)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
    )
    try:
        read_until(server, SERVER_READY, "benchmark server", timeout_seconds=30)
        yield f"opc.tcp://127.0.0.1:{port}"
    finally:
        teardown_server(server)


@milo_live
@pytest.mark.parametrize(
    "server_name,policy",
    [("milo", "None"), ("milo", "Basic256Sha256"), ("o6-python-callback", "Basic256Sha256")],
)
def test_milo_scalar_read_checksum_includes_warmup(tmp_path, server_name, policy):
    material = certificate_material(tmp_path) if policy != "None" else None
    server_secure = secure_arguments("server", material, policy) if material else []
    client_secure = secure_arguments("client", material, policy) if material else []
    server = run.server_command(server_name, Path("unused"), server_secure, policy, ())
    client = run.client_command("milo", Path("unused"), client_secure)
    env = sdk_workers.environment("milo")
    with _live_server(server, env if server_name == "milo" else None) as endpoint:
        cursor = NodeCursor(seed=1)
        warmup = sum(cursor.next() for _ in range(10))
        measured = sum(cursor.next() for _ in range(100))
        for mode in ("sync", "async"):
            result = subprocess.run(
                client + [
                    "--endpoint", endpoint, "--worker", mode,
                    "--seed", "1", "--warmup", "10", "--iterations", "100", "--max-outstanding", "8",
                ],
                input="\n", text=True, capture_output=True, check=True, timeout=30, env=env,
            )
            sample = run.parse_worker_result(result.stdout, "Milo client")
            assert int(sample["checksum"]) == warmup ^ (warmup + measured), mode


@milo_live
def test_milo_4k_read_fits_minimum_client_heap():
    # A retained write payload alongside the decoded 4K read exhausts this heap.
    size = run.resolve_array_size("4k")
    env = sdk_workers.environment("milo")
    server = sdk_workers.command("milo") + ["--array-sizes", str(size)]
    client = sdk_workers.client_command("milo", memory_bytes=256 * 1024**2)
    assert "-Xmx256m" in client
    with _live_server(server, env) as endpoint:
        result = subprocess.run(
            client + [
                "--endpoint", endpoint, "--operation", "read", "--worker", "sync",
                "--array-sizes", str(size), "--array-size", str(size), "--warmup", "1", "--iterations", "1",
            ],
            input="\n", text=True, capture_output=True, check=True, timeout=30, env=env,
        )
        sample = run.parse_worker_result(result.stdout, "Milo client")
        assert sample["values_per_operation"] == size
        assert int(sample["checksum"]) == size ^ (2 * size)
