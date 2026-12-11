"""市场 Runtime 是显式宿主能力，不导入包代码，不注册内置网关。"""
import asyncio
from pathlib import Path

import pytest

from praxismesh.plugins import HostServices, PluginManager
from praxismesh.plugins.manifest import PluginError
from praxismesh.runtime import runtime_for, runtime_names


def test_gateway_is_not_builtin(tmp_path):
    assert "orchestra" not in runtime_names()
    with pytest.raises(ValueError, match="未注册"):
        runtime_for("orchestra", tmp_path)
    from praxismesh.cli import parser
    # 名称语法可解析不代表已安装或可执行；实际创建仍在上面 fail-closed。
    assert parser().parse_args(["run", "task_fixture", "--runtime", "orchestra"]).runtime == "orchestra"


def test_optional_runtime_declaration_consumes_explicit_host_only(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    (package / "praxismesh-plugin.toml").write_text('''schema_version = 1
id = "example.runtime"
name = "可选 Runtime"
version = "1.0.0"
description = "显式宿主能力测试"
requires_praxismesh = ">=2.0.0a1,<3"
permissions = ["process.execute"]
profiles = []
[[extensions]]
id = "runtime"
point = "runtime"
kind = "declarative"
handler = "capability.call"
[extensions.config]
capability = "example.runtime"
''')
    (package / "__init__.py").write_text('raise RuntimeError("不得 import 插件包")')
    manager = PluginManager(tmp_path / "state")
    assert manager.install_directory(package)["enabled"] is False
    with pytest.raises(PluginError, match="权限"):
        manager.enable("example.runtime")
    manager.enable("example.runtime", granted_permissions=["process.execute"])
    with pytest.raises(PluginError, match="HostServices"):
        asyncio.run(manager.invoke("example.runtime", "runtime"))
    host = HostServices()
    calls = []
    def consume(arguments, invocation):
        calls.append(arguments)
        return {"status": "configured", "native_execution": False}
    host.register("example.runtime", consume, required_permissions=["process.execute"])
    result = asyncio.run(manager.invoke("example.runtime", "runtime", {"target": "fixture"}, host=host))
    assert result["result"]["native_execution"] is False
    assert calls == [{"target": "fixture"}]
    assert "orchestra" not in runtime_names()
    manager.disable("example.runtime")
    with pytest.raises(PluginError, match="未启用"):
        asyncio.run(manager.invoke("example.runtime", "runtime", host=host))


def test_core_discovery_does_not_require_plugin_extra(tmp_path, monkeypatch):
    from praxismesh.plugins import deployment
    state = tmp_path / "plugins"
    state.mkdir()
    (state / "registry.sqlite3").touch()
    monkeypatch.setattr(deployment, "find_spec", lambda name: None)
    assert runtime_names(tmp_path) == runtime_names()


def test_marketplace_index_is_pinned_external_source():
    from praxismesh.plugins import Registry
    index = Registry.read(Path(__file__).resolve().parents[1] / "praxismesh/plugins/index.json")
    entry = index.get("orchestra")
    assert entry["repository"] == "zhouguuyuan/orchestra"
    assert len(entry["revision"]) == 40
    assert "subdirectory" not in entry
