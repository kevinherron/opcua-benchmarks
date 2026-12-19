# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check S2OPC source selection without a network or a C toolchain."""

import json
import subprocess
from types import SimpleNamespace

import pytest

from bench import build, build_sdks
from common import sdk_workers


@pytest.mark.parametrize("ref", ["HEAD", "master", "v1.7.4", "abc1234", "a" * 41, "g" * 40])
def test_s2opc_rejects_non_commit_arguments(ref):
    with pytest.raises(SystemExit) as exc:
        build.parse_arguments(["--s2opc-commit", ref])
    assert exc.value.code == 2


def test_checkout_uses_the_requested_commit_not_the_branch_tip(tmp_path, monkeypatch):
    upstream = tmp_path / "upstream"
    upstream.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
            cwd=upstream, text=True,
        ).strip()

    git("init", "--quiet")
    git("commit", "--allow-empty", "--no-gpg-sign", "-m", "requested")
    commit = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "--no-gpg-sign", "-m", "newer")
    monkeypatch.setattr(build_sdks, "S2OPC_REPOSITORY", upstream.as_uri())
    source = build_sdks.checkout_s2opc(tmp_path / "source", commit, False)
    assert git("-C", str(source), "rev-parse", "HEAD") == commit

    # An annotated tag has a full object ID too, but checks out a different ID.
    git("tag", "--no-sign", "-a", "release", "-m", "release")
    with pytest.raises(RuntimeError, match="checkout resolved"):
        build_sdks.checkout_s2opc(tmp_path / "tag", git("rev-parse", "release"), False)


def test_s2opc_cache_and_run_identity_follow_the_selected_revision(tmp_path, monkeypatch):
    output = tmp_path / "build"
    calls = []

    def compile_worker(verbose, commit):
        calls.append(commit)
        (output / "server").write_bytes(b"identical worker")

    monkeypatch.setattr(build, "C_PROJECTS", ())
    monkeypatch.setattr(build, "build_steps", lambda: ())
    monkeypatch.setattr(build_sdks.platform, "system", lambda: "Linux")
    monkeypatch.setattr(build_sdks.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(sdk_workers.Sdk, "output", property(lambda self: output))
    monkeypatch.setattr(build_sdks, "build_s2opc", compile_worker)

    first, second = "a" * 40, "b" * 40
    assert build.main(["--s2opc"]) == 0
    assert build.main(["--s2opc-commit", first.upper()]) == 0
    assert build.main(["--s2opc-commit", first]) == 0
    saved = sdk_workers.preflight("s2opc", "throughput")
    assert saved["source_commit"] == first
    assert saved["sdk"].endswith(first[:12])
    assert build.main(["--s2opc-commit", second]) == 0
    current = sdk_workers.preflight("s2opc", "throughput")
    assert current["source_commit"] == second
    assert current["inputs"] != saved["inputs"]
    store = SimpleNamespace(
        results={1: {"runs": [{}], "config_key": {"pair": "milo:s2opc"}}},
        stored_metadata={"sdk_s2opc": saved}, metadata={},
    )
    with pytest.raises(RuntimeError, match="incompatible provenance"):
        sdk_workers.prepare_metadata(store, {"s2opc"}, "throughput", amend=True)

    assert build.main(["--s2opc"]) == 0
    assert calls == [None, first, second, None]
    marker = output / "provenance.json"
    restored = json.loads(marker.read_text())
    assert "source_commit" not in restored
    assert restored["sdk"] == sdk_workers.PINS["s2opc"]["sdk"]
    marker.write_text(json.dumps({**restored, "source_commit": second}))
    with pytest.raises(RuntimeError, match="sources, build steps or toolchain pins changed"):
        sdk_workers.preflight("s2opc", "throughput")
