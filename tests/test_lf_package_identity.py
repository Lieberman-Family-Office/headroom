"""Installed-wheel proof for the LF package identity."""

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

EXPECTED_NAME = "headroom-ai"
EXPECTED_VERSION = "0.36.5+lf1"


def _wheel_path() -> Path:
    value = os.environ.get("LF_HEADROOM_WHEEL")
    if not value:
        pytest.fail("LF_HEADROOM_WHEEL must name the built wheel")
    wheel = Path(value)
    assert wheel.is_file(), wheel
    return wheel


def _expected_sha256() -> str:
    value = os.environ.get("LF_HEADROOM_WHEEL_SHA256")
    if not value:
        pytest.fail("LF_HEADROOM_WHEEL_SHA256 must name the expected artifact receipt")
    assert len(value) == 64 and all(char in "0123456789abcdef" for char in value)
    return value


def _clean_env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("HEADROOM_VERSION", None)
    env.pop("HEADROOM_PACKAGE_VERSION", None)
    env.pop("HEADROOM_BUILD_VERSION", None)
    return env


def test_wheel_receipt_rejects_mutated_expected_sha(monkeypatch, tmp_path: Path) -> None:
    wheel = tmp_path / "headroom_ai-0.36.5+lf1-test.whl"
    wheel.write_bytes(b"wheel")
    monkeypatch.setenv("LF_HEADROOM_WHEEL", str(wheel))
    monkeypatch.setenv("LF_HEADROOM_WHEEL_SHA256", "0" * 64)

    assert hashlib.sha256(_wheel_path().read_bytes()).hexdigest() != _expected_sha256()


def test_built_wheel_has_lf_identity_and_installs(tmp_path: Path) -> None:
    wheel = _wheel_path()
    assert wheel.name.startswith("headroom_ai-0.36.5+lf1-")
    assert hashlib.sha256(wheel.read_bytes()).hexdigest() == _expected_sha256()

    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata_name = next(name for name in names if name.endswith(".dist-info/METADATA"))
        metadata = BytesParser(policy=default).parsebytes(archive.read(metadata_name))
        assert canonicalize_name(metadata["Name"]) == EXPECTED_NAME
        assert metadata["Version"] == EXPECTED_VERSION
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
    assert probe.stdout.splitlines() == [EXPECTED_VERSION, EXPECTED_VERSION]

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
        assert cli.stdout.strip() == f"headroom, version {EXPECTED_VERSION}"
