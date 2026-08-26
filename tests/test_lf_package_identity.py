"""Fork package identity contract."""

from __future__ import annotations

import ast
import subprocess
import sys
import zipfile
from pathlib import Path

import tomllib
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_NAME = "headroom-ai"
EXPECTED_VERSION = "0.36.5+lf1"


def _project() -> dict[str, object]:
    with (ROOT / "pyproject.toml").open("rb") as file:
        return tomllib.load(file)["project"]


def test_lf_package_identity_is_consistent(tmp_path: Path) -> None:
    project = _project()
    assert project["name"] == EXPECTED_NAME
    assert project["version"] == EXPECTED_VERSION

    runtime = subprocess.run(
        [sys.executable, "-c", "from headroom._version import get_version; print(get_version())"],
        cwd=ROOT,
        env={"HEADROOM_VERSION": EXPECTED_VERSION},
        capture_output=True,
        text=True,
        check=True,
    )
    assert runtime.stdout.strip() == EXPECTED_VERSION

    cli_tree = ast.parse((ROOT / "headroom" / "cli" / "main.py").read_text())
    version_option = next(
        decorator
        for node in cli_tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "main"
        for decorator in node.decorator_list
        if isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr == "version_option"
    )
    assert isinstance(version_option.args[0], ast.Call)
    assert isinstance(version_option.args[0].func, ast.Name)
    assert version_option.args[0].func.id == "get_version"

    wheel = tmp_path / "headroom_ai-0.36.5+lf1-py3-none-any.whl"
    dist_info = "headroom_ai-0.36.5+lf1.dist-info"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(
            f"{dist_info}/METADATA",
            f"Metadata-Version: 2.4\nName: {project['name']}\nVersion: {project['version']}\n",
        )

    with zipfile.ZipFile(wheel) as archive:
        metadata = archive.read(f"{dist_info}/METADATA").decode()
    assert canonicalize_name(str(project["name"])) == "headroom-ai"
    assert f"Version: {EXPECTED_VERSION}\n" in metadata
