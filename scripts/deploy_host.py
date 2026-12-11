#!/usr/bin/env python3
"""从源码主仓部署旧宿主兼容包；默认只计划，不接管配置、项目或服务。"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path

# 入口由用户从本源码仓显式运行，不从目标实例导入部署实现。
# SOURCE_ROOT 必须保持仓库根：legacy/AgentOS 是被部署的旧框架包，
# 不是可替代整个仓库的 source root（llm_gateway 等独立源码仍留在仓内）。
SOURCE_ROOT = Path(__file__).resolve().parents[1]
LEGACY_SOURCE_ROOT = SOURCE_ROOT / "legacy"
sys.path.insert(0, str(LEGACY_SOURCE_ROOT))

from AgentOS.environment.deployment.user_host import (  # noqa: E402
    DeploymentRefused, _source_package_root, apply_deployment, enumerate_source,
    plan_deployment, rollback_deployment,
)


def deploy(home: str | Path, *, apply=False, force=False) -> dict:
    host = Path(home).expanduser().absolute()
    if host.is_symlink():
        raise DeploymentRefused("宿主根不能是符号链接")
    package = host / "shared" / "AgentOS"
    if not apply:
        # 既有生产者要求包父目录已存在；新宿主计划阶段必须零目标写。
        if not package.parent.exists():
            rows = enumerate_source(_source_package_root(str(SOURCE_ROOT)))
            return {"status": "PLAN_READY", "home": str(host), "package": str(package),
                    "files": len(rows), "target_created": False,
                    "next": "加 --apply 部署共享包；入口切换需独立运行宿主 install。",
                    "boundary": "不修改 settings、入口、生产网关或业务数据"}
        return plan_deployment(str(SOURCE_ROOT), str(package), force=force)
    # 对每级写入路径拒绝链接；不存在的目录仅在显式 apply 后创建。
    for parent in [host, package.parent]:
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise DeploymentRefused(f"部署路径不是普通目录：{parent}")
    package.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    result = apply_deployment(str(SOURCE_ROOT), str(package), force=force,
                              by="source-repository")
    result["next_host_install"] = (
        f"python3 -m AgentOS.integrations.claude_code.user_host --home {shlex.quote(str(host))} install "
        f"--source-root {shlex.quote(str(SOURCE_ROOT))} --package-root {shlex.quote(str(package))} --adopt-launcher"
    )
    result["boundary"] = "只部署 shared/AgentOS；旧业务包、注册、网关、入口、settings 均未改写"
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", default="~/.claude/AgentOS")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--force", action="store_true", help="显式覆盖目标漂移；既有生产者先备份")
    parser.add_argument("--rollback", metavar="BUILD_ID")
    args = parser.parse_args(argv)
    try:
        if args.rollback:
            if args.apply or args.force:
                parser.error("--rollback 不与 --apply/--force 组合")
            package = Path(args.home).expanduser().absolute() / "shared/AgentOS"
            result = rollback_deployment(str(package), args.rollback, by="source-repository")
        else:
            result = deploy(args.home, apply=args.apply, force=args.force)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] in {"PLAN_READY", "DEPLOYED", "ROLLED_BACK"} else 1
    except (DeploymentRefused, OSError, ValueError) as exc:
        print(json.dumps({"status": "REFUSED", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
