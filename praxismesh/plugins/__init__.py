"""Public plugin SDK/lifecycle services; importing creates no state and imports no installed package."""
from .manager import PluginManager, Registry
from .manifest import Extension, Manifest, PluginError, UnsupportedPlugin
from .sdk import HostServices, Invocation, PluginSDK
from .sources import PackageLimits

__all__ = ["PluginManager", "Registry", "Manifest", "Extension", "PluginError", "UnsupportedPlugin",
           "PluginSDK", "HostServices", "Invocation", "PackageLimits"]
