"""Installed-wheel and committed LF build-attestation proof."""

from __future__ import annotations

import hashlib
import os
import subprocess
import zipfile
from email.parser import BytesParser
from email.policy import default
from pathlib import Path

import pytest
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
RECEIPT_PATH = ROOT / "docs/lf-build-receipts/headroom-ai-0.36.5+lf3.txt"
PREVIOUS_RECEIPT_PATH = ROOT / "docs/lf-build-receipts/headroom-ai-0.36.5+lf2.txt"
EXPECTED_NAME = "headroom-ai"
EXPECTED_VERSION = "0.36.5+lf3"
REQUIRED_RECEIPT_KEYS = {
    "source_commit",
    "upstream_commit",
    "upstream_describe",
    "distribution",
    "version",
    "wheel",
    "sha256",
    "platform",
    "python",
    "tests",
    "artifact_location",
}


def _wheel_path() -> Path:
    value = os.environ.get("LF_HEADROOM_WHEEL")
    if not value:
        pytest.fail("LF_HEADROOM_WHEEL must name the external built wheel")
    wheel = Path(value)
    assert wheel.is_file(), wheel
    return wheel


def _read_receipt(path: Path = RECEIPT_PATH) -> dict[str, str]:
    rows = [line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines()]
    assert all(len(row) == 2 and row[0] and row[1] for row in rows)
    receipt = dict(rows)
    assert len(receipt) == len(rows)
    assert receipt.keys() == REQUIRED_RECEIPT_KEYS
    assert len(receipt["sha256"]) == 64
    assert all(char in "0123456789abcdef" for char in receipt["sha256"])
    return receipt


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=check,
        capture_output=True,
        text=True,
    )


def _receipt_at(commit: str) -> dict[str, str]:
    content = _git("show", f"{commit}:{PREVIOUS_RECEIPT_PATH.relative_to(ROOT)}").stdout
    rows = [line.split("=", 1) for line in content.splitlines()]
    assert all(len(row) == 2 and row[0] and row[1] for row in rows)
    return dict(rows)


def _verify_receipt(receipt: dict[str, str], wheel: Path, attestation: str = "HEAD") -> None:
    assert canonicalize_name(receipt["distribution"]) == EXPECTED_NAME
    assert receipt["version"] == EXPECTED_VERSION
    assert receipt["wheel"] == wheel.name
    assert receipt["artifact_location"] == "external and untracked"
    assert hashlib.sha256(wheel.read_bytes()).hexdigest() == receipt["sha256"]

    parent = _git("rev-parse", f"{attestation}^").stdout.strip()
    assert receipt["source_commit"] == parent
    assert (
        _git(
            "merge-base", "--is-ancestor", receipt["source_commit"], attestation, check=False
        ).returncode
        == 0
    )
    previous_receipt = _receipt_at(parent)
    assert previous_receipt != receipt
    assert previous_receipt["source_commit"] != parent
    changed = set(_git("diff", "--name-only", parent, attestation).stdout.splitlines())
    assert changed == {RECEIPT_PATH.relative_to(ROOT).as_posix()}

    source_pyproject = _git("show", f"{parent}:pyproject.toml").stdout
    source_handler = _git("show", f"{parent}:headroom/proxy/handlers/openai.py").stdout
    source_policy = _git("show", f"{parent}:headroom/proxy/wire_debug_redaction_policy.py").stdout
    assert 'version = "0.36.5+lf3"' in source_pyproject
    assert '"x-9router-correlation-id"' in source_policy
    assert "_validated_9router_correlation_id" in source_handler
    assert "correlation_id=correlation_id" in source_handler


def _clean_env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("HEADROOM_VERSION", None)
    env.pop("HEADROOM_PACKAGE_VERSION", None)
    env.pop("HEADROOM_BUILD_VERSION", None)
    env.pop("LF_HEADROOM_WHEEL_SHA256", None)
    return env


def test_committed_receipt_attests_external_wheel_and_reviewed_source() -> None:
    _verify_receipt(_read_receipt(), _wheel_path())


def test_receipt_mutations_are_rejected(tmp_path: Path) -> None:
    wheel = _wheel_path()
    receipt = _read_receipt()
    mutations = (
        {**receipt, "sha256": "0" * 64},
        {**receipt, "source_commit": "0" * 40},
        {**receipt, "source_commit": _git("rev-parse", "upstream/main").stdout.strip()},
        {**receipt, "source_commit": _git("rev-parse", "HEAD^^").stdout.strip()},
        {**receipt, "distribution": "other-package"},
        {**receipt, "version": "0.36.5+lf1"},
    )
    for mutated in mutations:
        with pytest.raises((AssertionError, subprocess.CalledProcessError)):
            _verify_receipt(mutated, wheel)

    other = tmp_path / receipt["wheel"]
    other.write_bytes(b"different wheel")
    with pytest.raises(AssertionError):
        _verify_receipt(receipt, other)


def _synthetic_attestation(parent: str, extra_path: str, tmp_path: Path) -> str:
    env = os.environ.copy()
    env["GIT_INDEX_FILE"] = str(tmp_path / extra_path.replace("/", "_"))
    subprocess.run(["git", "read-tree", parent], cwd=ROOT, env=env, check=True)
    for path in (RECEIPT_PATH.relative_to(ROOT).as_posix(), extra_path):
        blob = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=ROOT,
            input=f"mutation:{path}\n",
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        subprocess.run(
            ["git", "update-index", "--add", "--cacheinfo", "100644", blob, path],
            cwd=ROOT,
            env=env,
            check=True,
        )
    tree = subprocess.run(
        ["git", "write-tree"], cwd=ROOT, env=env, text=True, capture_output=True, check=True
    ).stdout.strip()
    return subprocess.run(
        ["git", "commit-tree", tree, "-p", parent, "-m", "synthetic mutation"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()


def test_attestation_with_verifier_or_unrelated_change_is_rejected(tmp_path: Path) -> None:
    wheel = _wheel_path()
    receipt = _read_receipt()
    parent = receipt["source_commit"]
    for extra_path in (Path(__file__).relative_to(ROOT).as_posix(), "README.md"):
        attestation = _synthetic_attestation(parent, extra_path, tmp_path)
        with pytest.raises(AssertionError):
            _verify_receipt(receipt, wheel, attestation)


def test_built_wheel_has_lf_identity_and_installs(tmp_path: Path) -> None:
    wheel = _wheel_path()
    receipt = _read_receipt()
    _verify_receipt(receipt, wheel)

    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata_name = next(name for name in names if name.endswith(".dist-info/METADATA"))
        metadata = BytesParser(policy=default).parsebytes(archive.read(metadata_name))
        assert canonicalize_name(metadata["Name"]) == receipt["distribution"]
        assert metadata["Version"] == receipt["version"]
        assert "headroom/_version.py" in names
        assert any(name.startswith("headroom/_core.") for name in names)

    venv = tmp_path / "venv"
    subprocess.run(["uv", "venv", "--python", "3.12", str(venv)], check=True)
    python = venv / "bin" / "python"
    subprocess.run(
        ["uv", "pip", "install", "--python", str(python), str(wheel)],
        check=True,
        env=_clean_env(),
    )
    probe = subprocess.run(
        [
            str(python),
            "-c",
            (
                "import importlib.metadata; "
                "from headroom._version import get_version; "
                "print(importlib.metadata.version('headroom-ai')); "
                "print(get_version())"
            ),
        ],
        check=True,
        capture_output=True,
        text=True,
        env=_clean_env(),
        cwd=tmp_path,
    )
    assert probe.stdout.splitlines() == [receipt["version"], receipt["version"]]

    for command in (
        [str(venv / "bin" / "headroom"), "--version"],
        [str(python), "-m", "headroom.cli.main", "--version"],
    ):
        cli = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            env=_clean_env(),
            cwd=tmp_path,
        )
        assert cli.stdout.strip() == f"headroom, version {receipt['version']}"
