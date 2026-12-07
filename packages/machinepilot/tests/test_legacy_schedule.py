import json
import os
import sys
from pathlib import Path

import pytest

from machinepilot.config import ConfigError, default_policy
from machinepilot.plugins import legacy
from machinepilot.scheduling import render


def registry(tmp_path):
    source = tmp_path / "tc.json"
    source.write_text(json.dumps({"version": 1, "policies": [{"id": "temp", "name": "测试", "kind": "directory",
                       "root": str(tmp_path / "tmp"), "enabled": True, "retention_days": 7, "interval_hours": 24}]}))
    return source


def test_import_disabled_and_readonly(tmp_path):
    source = registry(tmp_path)
    before = source.read_bytes()
    resources = legacy.import_tc(source)
    assert source.read_bytes() == before
    res = resources[0]
    assert res["id"] == "tc-temp" and res["enabled"] is False
    assert res["authorization"] == {"trash": False, "ai": False}
    assert res["schedule"]["owner"] == "external"
    assert legacy.status(res)["recoverable"] is False
    assert legacy.preview_tc(res, tmp_path / "state")["status"] == "blocked"
    with pytest.raises(ConfigError):
        render(res, None, tmp_path / "units")


def test_malformed_legacy_kind_is_actionable_error(tmp_path):
    source = registry(tmp_path)
    data = json.loads(source.read_text())
    data["policies"][0]["kind"] = []
    source.write_text(json.dumps(data))
    with pytest.raises(ConfigError):
        legacy.import_tc(source)


def test_tg_reads_only_explicit_receipt(tmp_path):
    source = tmp_path / "tg.json"
    source.write_text(json.dumps({"scan_interval_hours": 6, "repositories": [{"id": "project", "source": "/example/repo", "mode": "review"}]}))
    receipt = tmp_path / "receipt.json"
    receipt.write_text('{"status":"reviewed","model":null}')
    before = set(tmp_path.iterdir())
    res = legacy.import_tg(source)[0]
    status = legacy.status(res, receipt)
    assert status["receipt"]["status"] == "reviewed" and status["receipt_verified_current"] is False
    assert set(tmp_path.iterdir()) == before
    assert status["platform_execution_enabled"] is False


def test_source_drift_and_duplicate_ids(tmp_path):
    source = registry(tmp_path)
    res = legacy.import_tc(source)[0]
    data = json.loads(source.read_text())
    data["policies"][0]["retention_days"] = 99
    source.write_text(json.dumps(data))
    assert legacy.status(res)["source_changed"] is True
    data["policies"].append(data["policies"][0])
    source.write_text(json.dumps(data))
    with pytest.raises(ConfigError, match="重复"):
        legacy.import_tc(source)


def test_tc_preview_redirects_state_and_registry(tmp_path):
    source = registry(tmp_path)
    original = source.read_bytes()
    tool = tmp_path / "fake_tc.py"
    tool.write_text("""import json,os,sys
from pathlib import Path
if sys.argv[1]=='enroll':
 print(json.dumps({'facts':{'content_read':False},'decision':'review_required'}))
else:
 config=Path(os.environ['TC_REGISTRY'])
 state=Path(os.environ['TC_STATE'])
 state.mkdir(parents=True)
 (state/'results.json').write_text('test')
 data=json.loads(config.read_text())
 assert len(data['policies'])==1
 print(json.dumps([{'status':'success','id':sys.argv[2]}]))
""")
    res = legacy.import_tc(source, tool)[0]
    result = legacy.preview_tc(res, tmp_path / "owned-state")
    assert result["status"] == "success" and result["mode"] == "preview"
    assert source.read_bytes() == original
    assert not (tmp_path / "state").exists()
    assert legacy.inspect_tc(tool, tmp_path, tmp_path / "owned-state")["facts"]["content_read"] is False


def native(tmp_path):
    root = tmp_path / "tmp"
    root.mkdir()
    return {"id": "temp", "plugin": "clean", "backend": "native", "path": str(root), "enabled": True,
            "authorization": {"trash": True, "ai": False}, "policy": default_policy("clean"), "runtime": None,
            "schedule": {"owner": "machinepilot", "interval_hours": 24}, "source": None}


def test_render_only_and_does_not_overwrite(tmp_path):
    res = native(tmp_path)
    units = tmp_path / "units"
    result = render(res, tmp_path / "control with space%$", units)
    assert result["enabled"] is False and result["installed"] is False
    content = (units / "machinepilot-temp.service").read_text()
    assert "--apply" in content and "-I" in content and "%%$$" in content
    timer = (units / "machinepilot-temp.timer").read_text()
    assert "OnUnitActiveSec=24h" in timer
    with pytest.raises(FileExistsError):
        render(res, tmp_path / "control", units)
    assert (units / "machinepilot-temp.service").read_text() == content


def test_render_rolls_back_only_own_new_file(tmp_path):
    res = native(tmp_path)
    units = tmp_path / "units"
    units.mkdir()
    existing = units / "machinepilot-temp.timer"
    existing.write_text("existing")
    with pytest.raises(FileExistsError):
        render(res, tmp_path / "control", units)
    assert existing.read_text() == "existing"
    assert not (units / "machinepilot-temp.service").exists()


def test_render_requires_enabled_authorized_resource(tmp_path):
    res = native(tmp_path)
    res["enabled"] = False
    with pytest.raises(ConfigError):
        render(res, None, tmp_path / "units")
    res["enabled"] = True
    res["authorization"]["trash"] = False
    with pytest.raises(ConfigError):
        render(res, None, tmp_path / "units")
