"""The Railway image installs this service with pip, which ships only the packages and data files listed in
pyproject.toml. A code folder or data file missing from that list works locally and in tests but is absent in
production (the big-day flag failed this way on 2026-12-21). These tests keep the list complete."""
from __future__ import annotations

import fnmatch
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {"tests", "output", "__pycache__", "build", "dist", "node_modules"}


def _config() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]


def _package_dirs():
    for init in ROOT.rglob("__init__.py"):
        rel = init.parent.relative_to(ROOT)
        if any(part in SKIP or part.startswith(".") or part.endswith(".egg-info") for part in rel.parts):
            continue
        yield rel


def test_every_code_folder_is_packaged():
    listed = set(_config()["packages"])
    missing = sorted(".".join(("technical_analysis_service", *rel.parts)) for rel in _package_dirs()
                     if ".".join(("technical_analysis_service", *rel.parts)) not in listed)
    assert not missing, f"add to [tool.setuptools] packages in pyproject.toml: {missing}"


def test_data_files_read_at_runtime_are_packaged():
    patterns = _config()["package-data"]["technical_analysis_service"]
    unshipped = []
    for rel in _package_dirs():
        if not rel.parts:  # service root: build and deploy config (railway.json), not runtime data
            continue
        for path in (ROOT / rel).iterdir():
            if path.suffix in {".json", ".yaml", ".yml", ".sql"} and path.is_file():
                name = path.relative_to(ROOT).as_posix()
                if not any(fnmatch.fnmatch(name, pattern) for pattern in patterns):
                    unshipped.append(name)
    assert not unshipped, f"add to [tool.setuptools.package-data] in pyproject.toml: {unshipped}"
