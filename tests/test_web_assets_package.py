"""Actual setuptools wheel/sdist with prebuilt assets; synthetic fixtures are not deliverable runtimes."""
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import zipfile


def test_real_build_metadata_includes_nested_assets_and_license_text(tmp_path):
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
    for name in ("pyproject.toml", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "MANIFEST.in", "setup.cfg", "RUST-LICENSES.txt"):
        shutil.copyfile(source / name, project / name)
    source_files = (
        "native/Cargo.toml", "native/Cargo.lock", "native/src/lib.rs", "native/README.md",
        "benchmarks/runner.py", "benchmarks/summarize.py", "benchmarks/README.md",
        "tests/test_benchmark_runner.py", "tests/test_benchmark_metrics.py",
        "tools/check_public_source.py", "tests/test_public_source.py", "docs/PUBLISHING.md",
        "scripts/bootstrap.py", "AGENTS.md", "docs/AGENT_DEPLOYMENT.md", "docs/CLIENT_INTEGRATION.md",
    )
    for relative in source_files:
        target = project / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / relative, target)
    result = subprocess.run([sys.executable, "-I", "-c",
                             "from setuptools.build_meta import build_wheel,build_sdist; "
                             "build_wheel('dist'); build_sdist('dist')"],
                            cwd=project, capture_output=True, text=True, timeout=240)
    assert result.returncode == 0, result.stdout + result.stderr
    wheel = next((project / "dist").glob("*.whl"))
    sdist = next((project / "dist").glob("*.tar.gz"))
    with zipfile.ZipFile(wheel) as archive:
        assert "_praxismesh_context_kernel.abi3.so" in archive.namelist()
        assert any(name.endswith("/licenses/RUST-LICENSES.txt") for name in archive.namelist())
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
        # setuptools adds an egg_info section to setup.cfg when building an sdist.
        assert b"py_limited_api = cp311" in archive.extractfile(f"{root}/setup.cfg").read()
        for relative in source_files:
            member = archive.extractfile(f"{root}/{relative}")
            assert member is not None, relative
            assert member.read() == (source / relative).read_bytes()
