"""统一 CLI；默认预览，真实修改必须有资源授权和 --apply。"""
import argparse
import copy
import json
import sys
import tempfile
from pathlib import Path

from . import __version__
from .config import (
    ConfigError,
    Paths,
    atomic_json,
    default_policy,
    empty_registry,
    fields,
    find_resource,
    identifier,
    load_registry,
    native_path,
    read_json,
    save_registry,
    validate_policy,
    validate_resource,
    validate_runtime,
)
from .store import BusyError, Store, write_lock


def parser():
    root = argparse.ArgumentParser(description="MachinePilot 本地策略维护；默认只预览", epilog="新平台资源：resource create/save --file、resource discover ID；旧 resource add/authorize 保留兼容。统一控制台与 Runtime/provider：console --help。")
    root.add_argument("--home", help="隔离配置与状态根目录（演示/测试推荐）")
    root.add_argument("--version", action="version", version=__version__)
    sub = root.add_subparsers(dest="command", required=True)
    sub.add_parser("compute", add_help=False, help="计算基准、线程预算与性能分析；mach compute --help")
    sub.add_parser("memory", add_help=False, help="内存/swap 优化（zswap、外置 USB swap）；mach memory --help")
    for family in ("clean", "git", "migrate"):
        sub.add_parser(family, add_help=False, help="完整插件入口；使用此子命令 --help 查看")
    for command in ("serve", "daemon", "console", "plugin", "automation", "market", "task"):
        sub.add_parser(command, add_help=False, help="统一平台入口；使用此子命令 --help 查看")
    sub.add_parser("init")
    sub.add_parser("plugins")
    resources = sub.add_parser("resource").add_subparsers(dest="action", required=True)
    resources.add_parser("list")
    add = resources.add_parser("add")
    add.add_argument("plugin", choices=["clean", "git"])
    add.add_argument("id")
    add.add_argument("path")
    add.add_argument("--retention-days", type=float, default=14)
    add.add_argument("--runtime")
    add.add_argument("--interval-hours", type=float, default=24)
    authorize = resources.add_parser("authorize")
    authorize.add_argument("id")
    authorize.add_argument("--trash", action="store_true")
    authorize.add_argument("--ai", action="store_true", help="明确授权将受管摘要交给选定 Runtime（可能外发/计费）")
    for action in ("enable", "disable", "show"):
        item = resources.add_parser(action)
        item.add_argument("id")
    runtime = sub.add_parser("runtime").add_subparsers(dest="action", required=True)
    runtime.add_parser("list")
    register = runtime.add_parser("add")
    register.add_argument("name")
    register.add_argument("--config", type=Path, required=True)
    policy = sub.add_parser("policy").add_subparsers(dest="action", required=True)
    propose = policy.add_parser("propose")
    propose.add_argument("id")
    propose.add_argument("--tc-tool", type=Path)
    accept = policy.add_parser("accept")
    accept.add_argument("id")
    accept.add_argument("file", type=Path)
    for action in ("plan", "run"):
        item = sub.add_parser(action)
        item.add_argument("id")
        if action == "run":
            item.add_argument("--apply", action="store_true")
    restore = sub.add_parser("restore")
    restore.add_argument("run_id")
    history = sub.add_parser("history")
    history.add_argument("--limit", type=int, default=20)
    imported = sub.add_parser("import").add_subparsers(dest="action", required=True)
    for name in ("tc", "tg"):
        item = imported.add_parser(name)
        item.add_argument("file", type=Path)
        if name == "tc":
            item.add_argument("--tool", type=Path)
    status = sub.add_parser("status")
    status.add_argument("id", nargs="?")
    status.add_argument("--receipt", type=Path)
    schedule = sub.add_parser("schedule").add_subparsers(dest="action", required=True)
    render = schedule.add_parser("render")
    render.add_argument("id")
    render.add_argument("--output", type=Path, required=True)
    return root


def _draft(resource, policy):
    validate_policy(resource["plugin"], policy)
    return {"version": 1, "resource_id": resource["id"], "enabled": False, "policy": policy}


def _check_plugin_ownership(paths, resource):
    from .plugin_cli import resource_views
    for item in resource_views(paths):
        same_path = resource.get("path") and item.get("path") and Path(resource["path"]).resolve() == Path(item["path"]).resolve()
        if item["plugin"] == resource["plugin"] and same_path:
            raise ConfigError(f"该资源由完整插件管理，请使用 {item['id']} 或 mach {item['plugin']}；不创建第二条队列")


def _execute(args, paths, data):
    if args.command == "init":
        if paths.registry.exists():
            raise ConfigError("登记表已存在；不会覆盖")
        save_registry(paths, empty_registry())
        return {"status": "success", "registry": str(paths.registry), "timers_enabled": False}
    if args.command == "plugins":
        return {"plugins": [{"id": "clean", "capabilities": ["preview", "permanent-clean", "activity-protection", "web", "system-maintenance", "quarantine", "restore"]},
                            {"id": "git", "capabilities": ["review", "maintain", "strict-merge", "same-sha-deploy"], "publication": "逐仓策略授权；迁移不扩权"}]}
    if args.command == "resource":
        if args.action == "list":
            from .plugin_cli import resource_views
            return {"resources": data["resources"] + resource_views(paths)}
        if args.action == "add":
            identifier(args.id)
            if any(item["id"] == args.id for item in data["resources"]):
                raise ConfigError("资源 id 已存在")
            path = native_path(str(Path(args.path).expanduser().absolute()), args.plugin)
            # 不能让清理范围包含配置/状态，也不能把已存在的回收区登记为新资源。
            if args.plugin == "clean":
                for protected in (paths.config, paths.state):
                    if protected.is_relative_to(path) or path.is_relative_to(protected):
                        raise ConfigError("清理范围与平台配置/状态重叠")
                if ".machinepilot-trash" in path.parts:
                    raise ConfigError("回收区不能登记为普通临时目录")
            policy = default_policy(args.plugin)
            if args.plugin == "clean":
                policy["retention_days"] = args.retention_days
            resource = {"id": args.id, "plugin": args.plugin, "backend": "native", "path": str(path),
                        "enabled": False, "authorization": {"trash": False, "ai": False}, "policy": policy,
                        "runtime": args.runtime, "schedule": {"owner": "machinepilot", "interval_hours": args.interval_hours}, "source": None}
            validate_resource(resource)
            _check_plugin_ownership(paths, resource)
            data["resources"].append(resource)
            save_registry(paths, data)
            return {"status": "success", "resource": resource, "next_action": "先 plan，再 authorize，最后 enable"}
        resource = find_resource(data, args.id)
        if args.action == "show":
            return resource
        if args.action == "authorize":
            if resource["backend"] != "native":
                raise ConfigError("外部管理资源不能授予平台执行权限")
            if not args.trash and not args.ai:
                raise ConfigError("需要明确选择 --trash 或 --ai")
            if args.trash and resource["plugin"] != "clean":
                raise ConfigError("仅 clean 支持 trash 授权")
            if args.ai and not resource["runtime"]:
                raise ConfigError("AI 授权前先在资源配置中指定已登记 Runtime")
            resource["authorization"]["trash"] |= args.trash
            resource["authorization"]["ai"] |= args.ai
        else:
            resource["enabled"] = args.action == "enable"
        save_registry(paths, data)
        return {"status": "success", "resource": resource}
    if args.command == "runtime":
        if args.action == "list":
            return {"runtimes": data["runtimes"]}
        identifier(args.name)
        if args.name in data["runtimes"]:
            raise ConfigError("Runtime 已存在；请明确编辑登记表，不自动覆盖")
        config = read_json(args.config)
        validate_runtime(config)
        data["runtimes"][args.name] = config
        save_registry(paths, data)
        return {"status": "success", "runtime": args.name, "note": "未调用模型；外部命令不是安全沙箱"}
    if args.command == "import":
        from .plugins import legacy
        imported = legacy.import_tc(args.file, tool=args.tool) if args.action == "tc" else legacy.import_tg(args.file)
        ids = {resource["id"] for resource in data["resources"]}
        if ids.intersection(resource["id"] for resource in imported):
            raise ConfigError("导入 id 与既有资源重复，未修改登记表")
        data["resources"].extend(imported)
        save_registry(paths, data)
        return {"status": "success", "imported": imported, "note": "默认禁用；原任务仍由外部工具调度"}
    if args.command == "history":
        if not 1 <= args.limit <= 1000:
            raise ConfigError("history limit 必须在1到1000之间")
        with Store(paths.state) as store:
            return {"runs": store.history(args.limit)}
    if args.command == "status":
        if args.id:
            resource = find_resource(data, args.id)
            if resource["backend"] != "native":
                from .plugins import legacy
                return legacy.status(resource, receipt=args.receipt)
            return {"resource": resource, "status": "enabled" if resource["enabled"] else "disabled"}
        from .plugin_cli import resource_views
        managed = resource_views(paths)
        return {"version": __version__, "resources": len(data["resources"]) + len(managed), "registry": str(paths.registry),
                "managed_plugins": managed, "publication_enabled": any(item.get("mode") == "maintain" and item["enabled"] for item in managed),
                "scheduling": "完整插件使用mach服务；普通隔离资源仍可单独渲染timer"}
    if args.command == "schedule":
        from .scheduling import render
        resource = find_resource(data, args.id)
        _check_plugin_ownership(paths, resource)
        return render(resource, paths.home, args.output)
    if args.command == "restore":
        from .plugins.clean import restore
        with Store(paths.state) as store:
            run_id = store.start_run(args.run_id, "restore")
            try:
                result = restore(store, args.run_id)
            except (OSError, ValueError, RuntimeError) as error:
                store.finish_run(run_id, "failed", {"error": str(error)})
                raise
            store.finish_run(run_id, result["status"], result)
            return {**result, "run_id": run_id}
    resource = find_resource(data, args.id)
    _check_plugin_ownership(paths, resource)
    if args.command == "policy":
        if resource["backend"] != "native":
            raise ConfigError("旧资源策略归原工具维护；不能通过提案更改授权或调度")
        if args.action == "accept":
            draft = read_json(args.file)
            fields(draft, {"version", "resource_id", "enabled", "policy"}, {"version", "resource_id", "enabled", "policy"})
            if type(draft["version"]) is not int or draft["version"] != 1 or draft["resource_id"] != resource["id"] or draft["enabled"] is not False:
                raise ConfigError("草稿必须 version=1、对应当前资源且 disabled")
            validate_policy(resource["plugin"], draft["policy"])
            resource["policy"] = draft["policy"]
            resource["enabled"] = False
            save_registry(paths, data)
            return {"status": "success", "resource": resource, "note": "策略已更新并禁用，需明确重新启用"}
        if resource["plugin"] != "clean":
            raise ConfigError("首版策略提案用于普通目录；Git 使用显式 scope")
        from .plugins.clean import plan
        facts = plan(resource)
        # 对模型仅提供聚合元数据，不提供本机路径、文件名或正文。
        context = {key: facts[key] for key in ("examined", "candidate_bytes", "skipped") if key in facts}
        context["scan_status"] = facts["status"]
        if args.tc_tool:
            from .plugins.legacy import inspect_tc
            detected = inspect_tc(args.tc_tool, resource["path"], paths.state)
            context["tc_facts"] = detected.get("facts", {})
        policy = copy.deepcopy(resource["policy"])
        metadata = {"provider": None, "model": None, "usage": None, "cost_usd": None}
        if resource["runtime"]:
            if not resource["authorization"]["ai"]:
                raise ConfigError("未授权 AI 输入外发；可不选 Runtime 使用离线提案")
            from .runtimes import run_runtime
            schema = {"type": "object", "additionalProperties": False,
                      "properties": {"retention_days": {"type": "number", "minimum": 0, "maximum": 3650}},
                      "required": ["retention_days"]}
            workspace = paths.state / "runtime-workspaces"
            workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.TemporaryDirectory(dir=workspace) as directory:
                reply = run_runtime(data["runtimes"][resource["runtime"]],
                                    {"task": "仅根据聚合元数据建议临时文件保留天数；不能改变授权或范围", "context": context, "output_schema": schema}, Path(directory))
            fields(reply["output"], {"retention_days"}, {"retention_days"})
            policy["retention_days"] = reply["output"]["retention_days"]
            metadata = {key: reply.get(key) for key in metadata}
        draft = _draft(resource, policy)
        target = paths.config / "drafts" / f"{resource['id']}.json"
        atomic_json(target, draft)
        return {"status": "draft", "file": str(target), "draft": draft, "facts": context, **metadata}
    if resource["backend"] != "native":
        from .plugins import legacy
        if args.command == "run" and args.apply:
            raise ConfigError("旧资源仍由原工具执行；不代理永久删除或绕过 Git review 边界")
        if resource["backend"] == "tc":
            return legacy.preview_tc(resource, paths.state)
        return legacy.status(resource)
    from .plugins import clean
    if args.command == "plan" or not args.apply:
        if resource["plugin"] == "clean":
            return clean.plan(resource)
        from .plugins.git_review import inspect
        return inspect(resource)
    if not resource["enabled"]:
        return {"status": "skipped", "reason": "disabled", "resource_id": resource["id"]}
    with Store(paths.state) as store:
        run_id = store.start_run(resource["id"], "apply" if resource["plugin"] == "clean" else "review")
        try:
            if resource["plugin"] == "clean":
                result = clean.apply(resource, store, run_id)
            else:
                from .plugins.git_review import review
                runtime = data["runtimes"].get(resource["runtime"])
                result = review(resource, runtime, paths.state, cache=store.cache_get(resource["id"]))
                if result["status"] == "reviewed":
                    store.cache_set(resource["id"], result)
            store.finish_run(run_id, result["status"], result)
            return {**result, "run_id": run_id}
        except (OSError, ValueError, RuntimeError) as error:
            store.finish_run(run_id, "failed", {"error": str(error)})
            raise


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["memory"]:
        # 独立的标准库模块：sudo 下也不依赖平台配置、锁或第三方包。
        from .memory import main as memory_main
        return memory_main(argv[1:])
    try:
        if argv[:1] == ['compute']:
            from .compute import main as compute_main
            return compute_main(argv[1:])
        from .platform_cli import dispatch as platform_dispatch
        from .platform_cli import route
        platform_route = route(argv)
        if platform_route is not None:
            from pydantic import ValidationError

            from .core.models import validation_details
            try:
                return platform_dispatch(*platform_route)
            except ValidationError as error:
                raise ConfigError('参数不符合 Schema：\n' + validation_details(error)) from None
        from .plugin_cli import dispatch, early_route
        routed = early_route(argv)
        if routed is not None:
            return dispatch(*routed)
    except (OSError, ValueError, RuntimeError) as error:
        print(json.dumps({"status": "failed", "error": str(error)}, ensure_ascii=False))
        return 1
    args = parser().parse_args(argv)
    try:
        paths = Paths.resolve(args.home)
        # 首版所有命令共用一个非阻塞锁；读取仅串行短任务，不构建复杂锁图。
        with write_lock(paths.state):
            result = _execute(args, paths, load_registry(paths))
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 1 if result.get("status") in {"failed", "blocked", "partial", "incomplete", "stale", "unsupported"} else 0
    except BusyError as error:
        print(json.dumps({"status": "skipped", "reason": "busy", "error": str(error)}, ensure_ascii=False))
        return 75
    except (OSError, ValueError, RuntimeError) as error:
        print(json.dumps({"status": "failed", "error": str(error), "next_action": "检查资源配置、授权或错误所指条件后重试"}, ensure_ascii=False))
        return 1
