import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from machinepilot.config import (ConfigError, Paths, default_policy, empty_registry,
                                 parse_json, save_registry, validate_policy)
from machinepilot.plugins import clean
from machinepilot.process import ProcessError, run_process
from machinepilot.store import BusyError, Store, write_lock

ENTRY = Path(__file__).resolve().parents[1] / "machinepilot.py"


def resource(root):
    return {"id": "temp", "plugin": "clean", "backend": "native", "path": str(root), "enabled": True,
            "authorization": {"trash": True, "ai": False}, "policy": {**default_policy("clean"), "retention_days": 1},
            "runtime": None, "schedule": {"owner": "machinepilot", "interval_hours": 24}, "source": None}


def old_file(root, name="old.txt"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("保留原文")
    os.utime(path, (time.time() - 3 * 86400,) * 2)
    return path


def cli(home, *args):
    return subprocess.run([sys.executable, "-I", str(ENTRY), "--home", str(home), *args], text=True, capture_output=True, timeout=10)


def test_strict_config():
    with pytest.raises(ValueError):
        parse_json('{"a":1,"a":2}')
    with pytest.raises(ValueError):
        parse_json('{"a":NaN}')
    with pytest.raises(ConfigError):
        validate_policy("clean", {**default_policy("clean"), "shell": "rm"})
    with pytest.raises(ConfigError):
        validate_policy("clean", {**default_policy("clean"), "max_files": True})
    from machinepilot.config import validate_runtime
    with pytest.raises(ConfigError):
        validate_runtime({"kind": []})


def test_preview_quarantine_restore(tmp_path):
    root = tmp_path / "tmp"
    root.mkdir()
    original = old_file(root)
    fresh = root / "fresh.txt"
    fresh.write_text("新文件")
    res = resource(root)
    preview = clean.plan(res)
    assert preview["status"] == "ready"
    assert [x["relative_path"] for x in preview["candidates"]] == ["old.txt"]
    assert original.read_text() == "保留原文"
    with Store(tmp_path / "state") as store:
        run_id = store.start_run("temp", "apply")
        result = clean.apply(res, store, run_id)
        assert result["status"] == "success" and result["moved"] == 1
        assert not original.exists() and fresh.exists()
        assert clean.plan(res)["candidates"] == []
        assert clean.restore(store, run_id)["restored"] == 1
        assert original.read_text() == "保留原文"
        assert clean.restore(store, run_id)["restored"] == 0


def test_restore_never_overwrites(tmp_path):
    root = tmp_path / "tmp"
    root.mkdir()
    original = old_file(root)
    with Store(tmp_path / "state") as store:
        run_id = store.start_run("temp", "apply")
        clean.apply(resource(root), store, run_id)
        original.write_text("新内容")
        result = clean.restore(store, run_id)
        assert result["status"] == "partial"
        assert original.read_text() == "新内容"
        assert Path(store.trash_list(run_id)[0]["destination"]).read_text() == "保留原文"


def test_symlink_secrets_hardlink_and_project_root(tmp_path):
    root = tmp_path / "tmp"
    root.mkdir()
    secret = old_file(root, ".env")
    old_file(root, "db.sqlite-wal")
    outside = old_file(tmp_path, "outside.txt")
    (root / "link").symlink_to(outside)
    hard = old_file(root, "hard")
    os.link(hard, root / "hard2")
    assert clean.plan(resource(root))["candidates"] == []
    assert secret.exists() and outside.exists()
    (root / "pyproject.toml").write_text("")
    with pytest.raises(ConfigError):
        clean.plan(resource(root))


def test_changed_candidate_preserved(tmp_path):
    root = tmp_path / "tmp"
    root.mkdir()
    original = old_file(root)
    res = resource(root)
    preview = clean.plan(res)
    original.write_text("已经改变")
    with Store(tmp_path / "state") as store:
        run_id = store.start_run("temp", "apply")
        result = clean.apply(res, store, run_id, preview)
        assert result["status"] == "partial"
        assert original.read_text() == "已经改变"


def test_incomplete_scan_does_not_apply(tmp_path):
    root = tmp_path / "tmp"
    root.mkdir()
    first = old_file(root, "a")
    old_file(root, "b")
    res = resource(root)
    res["policy"]["max_files"] = 1
    with Store(tmp_path / "state") as store:
        result = clean.apply(res, store, store.start_run("temp", "apply"))
        assert result["status"] == "incomplete"
        assert first.exists() and not (root / clean.TRASH_NAME).exists()


def test_unauthorized_and_cross_device_blocked(tmp_path, monkeypatch):
    root = tmp_path / "tmp"
    root.mkdir()
    original = old_file(root)
    res = resource(root)
    with Store(tmp_path / "state") as store:
        res["authorization"]["trash"] = False
        with pytest.raises(ConfigError):
            clean.apply(res, store, store.start_run("temp", "apply"))
        res["authorization"]["trash"] = True
        def exdev(*args):
            raise OSError(18, "跨文件系统")
        monkeypatch.setattr(clean, "_rename_no_replace", exdev)
        assert clean.apply(res, store, store.start_run("temp", "apply"))["status"] == "partial"
        assert original.exists()


def test_interrupted_move_can_be_reconciled(tmp_path, monkeypatch):
    root = tmp_path / "tmp"
    root.mkdir()
    original = old_file(root)
    with Store(tmp_path / "state") as store:
        run_id = store.start_run("temp", "apply")
        update = store.trash_update
        def interrupted(item, state, error=None):
            if state == "quarantined":
                raise RuntimeError("模拟落库前中断")
            update(item, state, error)
        monkeypatch.setattr(store, "trash_update", interrupted)
        assert clean.apply(resource(root), store, run_id)["status"] == "partial"
        assert not original.exists()
        monkeypatch.setattr(store, "trash_update", update)
        assert clean.restore(store, run_id)["status"] == "success"
        assert original.exists()


def test_global_lock_and_history(tmp_path):
    with write_lock(tmp_path):
        with pytest.raises(BusyError):
            with write_lock(tmp_path):
                pass
    with Store(tmp_path) as store:
        run_id = store.start_run("temp", "preview")
        store.finish_run(run_id, "success", {"files": 1})
        assert store.history()[0]["result"]["files"] == 1


def test_bounded_process_timeout_and_output(tmp_path):
    pid_file = tmp_path / "child.pid"
    script = ("import subprocess,sys,time; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']);"
              f"open({str(pid_file)!r},'w').write(str(p.pid));time.sleep(60)")
    with pytest.raises(ProcessError, match="超时"):
        run_process([sys.executable, "-I", "-c", script], timeout=0.3)
    child = int(pid_file.read_text())
    proc = Path(f"/proc/{child}/stat")
    if proc.exists():
        assert proc.read_text().split()[2] == "Z"
    with pytest.raises(ProcessError, match="超过"):
        run_process([sys.executable, "-I", "-c", "print('x'*50000)"], max_output_bytes=1024)


def test_cli_complete_clean_flow(tmp_path):
    home = tmp_path / "control"
    root = tmp_path / "tmp"
    root.mkdir()
    original = old_file(root)
    assert cli(home, "init").returncode == 0
    assert cli(home, "resource", "add", "clean", "temp", str(root), "--retention-days", "1").returncode == 0
    preview = cli(home, "plan", "temp")
    assert preview.returncode == 0 and json.loads(preview.stdout)["status"] == "ready"
    assert json.loads(cli(home, "run", "temp", "--apply").stdout)["reason"] == "disabled"
    assert cli(home, "resource", "authorize", "temp", "--trash").returncode == 0
    assert cli(home, "resource", "enable", "temp").returncode == 0
    result = cli(home, "run", "temp", "--apply")
    assert result.returncode == 0, result.stdout + result.stderr
    run_id = json.loads(result.stdout)["run_id"]
    assert not original.exists()
    assert cli(home, "restore", run_id).returncode == 0
    assert original.read_text() == "保留原文"
    assert len(json.loads(cli(home, "history").stdout)["runs"]) == 2


def test_policy_accept_cannot_grant_permissions(tmp_path):
    home = tmp_path / "control"
    root = tmp_path / "tmp"
    root.mkdir()
    assert cli(home, "resource", "add", "clean", "temp", str(root)).returncode == 0
    proposed = json.loads(cli(home, "policy", "propose", "temp").stdout)
    assert proposed["status"] == "draft" and proposed["usage"] is None
    draft = Path(proposed["file"])
    malicious = json.loads(draft.read_text())
    malicious["authorization"] = {"trash": True}
    draft.write_text(json.dumps(malicious))
    assert cli(home, "policy", "accept", "temp", str(draft)).returncode == 1
    resource_config = json.loads(cli(home, "resource", "show", "temp").stdout)
    assert resource_config["authorization"]["trash"] is False
