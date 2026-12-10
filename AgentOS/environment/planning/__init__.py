"""`environment/planning/`：静态核对计划 + 能力规划。

两种计划刻意分开，⛔ 不合并成一个「环境计划」：
- `static_plan.build(profile)`：对**已观测配置**做无写入的修复/取证计划（原 `planning.py`）；
- `capability_planner.plan(project_root)`：按项目特征规划**应当具备**的能力（可能不存在）。
前者回答「现有配置坏没坏」，后者回答「该不该新增能力」。
"""
from AgentOS.environment.planning.static_plan import build          # noqa: F401

__all__ = ["build"]
