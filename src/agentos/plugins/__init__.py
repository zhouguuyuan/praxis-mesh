"""公开插件SDK与生命周期服务；导入时不创建状态或导入安装包。"""
from .manager import PluginManager, Registry
from .manifest import Extension, Manifest, PluginError, UnsupportedPlugin
from .sdk import HostServices, Invocation, PluginSDK
from .sources import PackageLimits

__all__ = ["PluginManager", "Registry", "Manifest", "Extension", "PluginError", "UnsupportedPlugin",
           "PluginSDK", "HostServices", "Invocation", "PackageLimits"]
