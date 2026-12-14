"""Actual setuptools wheel/sdist with prebuilt assets; synthetic fixtures are not deliverable runtimes."""
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import zipfile

import pytest


def test_real_build_metadata_includes_nested_assets_and_license_text(tmp_path):
    pytest.importorskip("setuptools", minversion="77")
    source = Path(__file__).resolve().parents[1]
    project = tmp_path / "package-fixture"
    package = project / "praxismesh"
    assets = package / "_web" / "assets" / "nested"
    assets.mkdir(parents=True)
    (package / "__init__.py").write_text('"""Packaging-data fixture, not runtime implementation."""\n')
    (package / "_client").mkdir()
    skill = (source / "praxismesh" / "_client" / "SKILL.md").read_bytes()
    (package / "_client" / "SKILL.md").write_bytes(skill)
    (package / "_web" / "index.html").write_text("<!doctype html><div>asset fixture</div>")
    (assets / "chunk.js").write_text("export const fixture=1;")
    (assets.parent / "third-party-licenses.txt").write_text("Synthetic license fixture.")
    for name in ("pyproject.toml", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "MANIFEST.in"):
        shutil.copyfile(source / name, project / name)
    benchmark_files = (
        "benchmarks/runner.py", "benchmarks/summarize.py", "benchmarks/README.md",
        "tests/test_benchmark_runner.py", "tests/test_benchmark_metrics.py",
        "tools/check_public_source.py", "tests/test_public_source.py", "docs/PUBLISHING.md",
        "scripts/bootstrap.py", "AGENTS.md", "docs/AGENT_DEPLOYMENT.md", "docs/CLIENT_INTEGRATION.md",
    )
    for relative in benchmark_files:
        target = project / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / relative, target)
    result = subprocess.run([sys.executable, "-I", "-c",
                             "from setuptools.build_meta import build_wheel,build_sdist; "
                             "build_wheel('dist'); build_sdist('dist')"],
                            cwd=project, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    wheel = next((project / "dist").glob("*.whl"))
    sdist = next((project / "dist").glob("*.tar.gz"))
    with zipfile.ZipFile(wheel) as archive:
        assert archive.read("praxismesh/_client/SKILL.md") == skill
        assert archive.read("praxismesh/_web/index.html").startswith(b"<!doctype html>")
        assert archive.read("praxismesh/_web/assets/nested/chunk.js") == b"export const fixture=1;"
        assert archive.read("praxismesh/_web/assets/third-party-licenses.txt") == b"Synthetic license fixture."
        metadata = archive.read(next(name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))).decode()
        assert "License-Expression: MIT" in metadata
        assert "Project-URL: Source, https://github.com/zhouguuyuan/praxis-mesh" in metadata
        entries = archive.read(next(name for name in archive.namelist() if name.endswith(".dist-info/entry_points.txt"))).decode()
        assert "praxismesh = praxismesh.cli:main" in entries
        assert "agentos =" not in entries
        license_text = archive.read(next(name for name in archive.namelist() if name.endswith("/licenses/LICENSE"))).decode()
        assert "PraxisMesh contributors (formerly AgentOS)" in license_text
    with tarfile.open(sdist) as archive:
        names = archive.getnames()
        assert any(name.endswith("/praxismesh/_client/SKILL.md") for name in names)
        for relative in ("index.html", "assets/nested/chunk.js", "assets/third-party-licenses.txt"):
            assert any(name.endswith("/praxismesh/_web/" + relative) for name in names)
        root = names[0].split("/", 1)[0]
        for relative in benchmark_files:
            member = archive.extractfile(f"{root}/{relative}")
            assert member is not None, relative
            assert member.read() == (source / relative).read_bytes()
