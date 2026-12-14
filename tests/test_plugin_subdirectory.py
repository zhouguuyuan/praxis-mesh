"""Actual pinned-source monorepo subdirectory installation/consumption and whole-archive boundaries."""
import asyncio
import io
from pathlib import Path
import subprocess
import tarfile

import pytest

from praxismesh.plugins import PackageLimits, PluginError, PluginManager, Registry
from praxismesh.plugins.sources import extract_github, package_subdirectory, select_package


ROOT = Path(__file__).resolve().parents[1]
REVISION = "a" * 40  # Synthetic downloader fixture only, not a published version.
MANIFEST = (ROOT / "examples/plugin/praxismesh-plugin.toml").read_bytes()


def archive(entries=None, *, unrelated=0, selected_extra=0):
    rows = [("repo/examples/plugin/praxismesh-plugin.toml", MANIFEST),
            ("repo/examples/plugin/payload.txt", b"selected data")]
    rows.extend((f"repo/unrelated/{n}.txt", b"not installed") for n in range(unrelated))
    rows.extend((f"repo/examples/plugin/extra/{n}.txt", b"selected") for n in range(selected_extra))
    rows.extend(entries or ())
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        for name, value in rows:
            if isinstance(value, tarfile.TarInfo):
                tar.addfile(value)
            else:
                entry = tarfile.TarInfo(name)
                entry.size = len(value)
                tar.addfile(entry, io.BytesIO(value))
    return stream.getvalue()


def manager(tmp_path, **kwargs):
    return PluginManager(tmp_path / "state", platform_version="2.0.0a1", **kwargs)


def install(service, data=None, **kwargs):
    raw = archive() if data is None else data
    return service.install_github("example/repository", REVISION, subdirectory="examples/plugin",
                                  downloader=lambda *args: raw, **kwargs)


def index(**extra):
    return {"schema": "agentos.plugin-index/1", "plugins": [{
        "id": "example.context", "repository": "example/repository", "revision": REVISION,
        "version": "1.0.0", "description": "Synthetic source fixture, not an official release entry",
        "subdirectory": "examples/plugin", **extra}]}


def test_selected_package_installs_disabled_then_consumes_real_template(tmp_path):
    service = manager(tmp_path)
    row = install(service)
    assert row["enabled"] is False
    assert row["source"]["subdirectory"] == "examples/plugin"
    slot = service.packages / "example.context/1.0.0"
    assert (slot / "payload.txt").read_text() == "selected data"
    assert not (slot / "unrelated").exists()
    assert list(service.staging.iterdir()) == []
    service.enable("example.context")
    result = asyncio.run(service.invoke("example.context", "summary", {
        "workspace_name": "Subdirectory project", "task_goal": "Actual consumption test"}))
    assert "Subdirectory project" in result["result"]["content"]
    assert "Actual consumption test" in result["result"]["content"]
    assert result["instruction_priority"] == "data_only"


def test_root_default_contract_and_source_shape_are_unchanged(tmp_path):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        member = tarfile.TarInfo("repo/praxismesh-plugin.toml")
        member.size = len(MANIFEST)
        tar.addfile(member, io.BytesIO(MANIFEST))
    service = manager(tmp_path)
    row = service.install_github("example/repository", REVISION, downloader=lambda *args: stream.getvalue())
    assert row["source"] == {"kind": "github", "repository": "example/repository", "revision": REVISION}
    assert row["enabled"] is False


@pytest.mark.parametrize("path", ["", ".", "..", "../plugin", "./plugin", "/plugin", "//host/path",
                                  "a/../b", "a/./b", "a//b", "a/", "a\\b", "C:/plugin",
                                  "a\x00b", "a\nb", "a\x7fb", "%2e%2e/plugin", "a?b", "a#b",
                                  "x" * 513, "/".join(["a"] * 25), 1, True])
def test_bad_subdirectory_is_rejected_before_download(tmp_path, path):
    service = manager(tmp_path)
    called = []
    with pytest.raises(PluginError) as error:
        service.install_github("example/repository", REVISION, subdirectory=path,
                               downloader=lambda *args: called.append(args))
    assert error.value.code == "invalid_subdirectory"
    assert called == [] and service.list() == []


def test_canonical_unicode_relative_subdirectory_is_valid():
    assert package_subdirectory("Extension/context") == "Extension/context"
    assert package_subdirectory(None) is None


def test_missing_or_file_subdirectory_preserves_registry_and_cleans_staging(tmp_path):
    service = manager(tmp_path)
    with pytest.raises(PluginError) as error:
        service.install_github("example/repository", REVISION, subdirectory="missing",
                               downloader=lambda *args: archive())
    assert error.value.code == "subdirectory_missing_or_unsafe"
    assert service.list() == [] and list(service.staging.iterdir()) == []
    raw = archive(entries=[("repo/file", b"not a directory")])
    with pytest.raises(PluginError):
        service.install_github("example/repository", REVISION, subdirectory="file", downloader=lambda *args: raw)
    assert service.list() == []


def test_selector_rejects_link_at_any_component(tmp_path):
    root, other = tmp_path / "root", tmp_path / "other"
    root.mkdir()
    other.mkdir()
    (root / "alias").symlink_to(other, target_is_directory=True)
    with pytest.raises(PluginError) as error:
        select_package(root, "alias/plugin")
    assert error.value.code == "subdirectory_missing_or_unsafe"


def test_registry_path_is_bound_and_cannot_be_overridden(tmp_path):
    service = manager(tmp_path)
    registry = Registry(index())
    assert registry.get("example.context")["subdirectory"] == "examples/plugin"
    row = service.install_from_registry(registry, "example.context", downloader=lambda *args: archive())
    assert row["source"]["subdirectory"] == "examples/plugin"
    with pytest.raises(PluginError) as error:
        service.install_from_registry(registry, "example.context", subdirectory="other", downloader=lambda *args: archive())
    assert error.value.code == "source_mismatch"


@pytest.mark.parametrize("path", [None, "../plugin", "/plugin", "a/../b", ""])
def test_registry_rejects_invalid_optional_subdirectory(path):
    with pytest.raises(PluginError):
        Registry(index(subdirectory=path))


@pytest.mark.parametrize("field,value,code", [("id", "different.plugin", "identity_mismatch"),
                                              ("version", "9.0.0", "version_mismatch")])
def test_registry_subdirectory_still_enforces_manifest_identity(tmp_path, field, value, code):
    service = manager(tmp_path)
    registry = Registry(index(**{field: value}))
    with pytest.raises(PluginError) as error:
        service.install_from_registry(registry, value if field == "id" else "example.context",
                                      downloader=lambda *args: archive())
    assert error.value.code == code and service.list() == []


def test_monorepo_more_than_512_unrelated_headers_can_install_small_selected_package(tmp_path):
    service = manager(tmp_path)
    raw = archive(unrelated=600)
    row = install(service, raw)
    assert row["id"] == "example.context"
    assert not (service.packages / "example.context/1.0.0/unrelated").exists()
    # Root installation retains the512-member budget; the new field must not relax existing contracts.
    other = PluginManager(tmp_path / "other", platform_version="2.0.0a1")
    with pytest.raises(PluginError) as error:
        other.install_github("example/repository", REVISION, downloader=lambda *args: raw)
    assert error.value.code == "archive_limit"


def test_unrelated_repository_content_is_never_materialized(tmp_path):
    destination = tmp_path / "extract"
    destination.mkdir()
    root = extract_github(archive(unrelated=600), destination, PackageLimits(), subdirectory="examples/plugin")
    assert not (root / "unrelated").exists()
    assert (select_package(root, "examples/plugin") / "payload.txt").is_file()


@pytest.mark.parametrize("kwargs", [{"unrelated": 4096}, {"selected_extra": 512}])
def test_archive_header_and_selected_package_budgets_remain_enforced(tmp_path, kwargs):
    service = manager(tmp_path)
    with pytest.raises(PluginError) as error:
        install(service, archive(**kwargs))
    assert error.value.code == "archive_limit" and service.list() == []


@pytest.mark.parametrize("limits", [PackageLimits(max_download_bytes=10), PackageLimits(max_tar_bytes=1024),
                                    PackageLimits(max_file_bytes=32), PackageLimits(max_total_bytes=32),
                                    PackageLimits(max_depth=2), PackageLimits(max_archive_entries=1)])
def test_subdirectory_does_not_bypass_download_tar_or_selected_byte_depth_limits(tmp_path, limits):
    service = manager(tmp_path, limits=limits)
    with pytest.raises(PluginError):
        install(service)
    assert service.list() == []


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "traversal", "duplicate", "multi_root", "topology"])
def test_unsafe_unrelated_headers_are_rejected_even_after_selected_package(tmp_path, kind):
    name = "repo/outside"
    if kind in {"symlink", "hardlink", "fifo"}:
        member = tarfile.TarInfo(name)
        member.type = {"symlink": tarfile.SYMTYPE, "hardlink": tarfile.LNKTYPE, "fifo": tarfile.FIFOTYPE}[kind]
        member.linkname = "../../outside"
        rows = [(name, member)]
    elif kind == "traversal":
        rows = [("repo/../outside", b"bad")]
    elif kind == "duplicate":
        rows = [(name, b"a"), (name, b"b")]
    elif kind == "multi_root":
        rows = [("other/file", b"bad")]
    else:
        rows = [("repo/parent/child", b"a"), ("repo/parent", b"not a directory")]
    service = manager(tmp_path)
    with pytest.raises(PluginError) as error:
        install(service, archive(entries=rows))
    assert error.value.code == "unsafe_archive" and service.list() == []


def test_whole_current_tracked_repository_is_a_legal_local_archive_producer(tmp_path):
    # Archive actual local Git HEAD without accessing GitHub or implying a public release/network download.
    result = subprocess.run(["git", "archive", "--format=tar.gz", "--prefix=repo/", "HEAD"],
                            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, check=True)
    service = manager(tmp_path)
    row = install(service, result.stdout)
    assert row["id"] == "example.context" and row["enabled"] is False
    assert set(item.name for item in (service.packages / "example.context/1.0.0").iterdir()) == {
        "praxismesh-plugin.toml", "README.md", "_praxismesh-install.json"}


def test_unrelated_setup_script_is_never_executed(tmp_path):
    marker = tmp_path / "executed"
    raw = archive(entries=[("repo/setup.py", f'open({str(marker)!r},"w").write("no")'.encode())])
    service = manager(tmp_path)
    install(service, raw)
    assert not marker.exists()


def test_old_registry_without_subdirectory_preserves_entry_shape():
    document = index()
    del document["plugins"][0]["subdirectory"]
    registry = Registry(document)
    assert "subdirectory" not in registry.entries()[0]
