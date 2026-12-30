"""命令行只解析输入，业务统一进入 Platform。"""
from __future__ import annotations

import argparse
from dataclasses import asdict, is_dataclass
import json
from pathlib import Path
import sqlite3
import sys

from .patrol import DEFAULT_INTERVAL_SECONDS as PATROL_INTERVAL
from .sdk import Platform


def _json(value):
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(type(value).__name__)


def output(value):
    print(json.dumps(value, default=_json, ensure_ascii=False, indent=2))


def _coordinate_payload(action):
    if action == "status":
        return {}
    if sys.stdin.isatty():
        raise ValueError('请从 stdin 管道提供 JSON；示例见 coordinate --help')
    raw = sys.stdin.read(256 * 1024 + 1)
    if len(raw) > 256 * 1024:
        raise ValueError("coordinate stdin 超过 256K 字符")
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError("coordinate stdin 必须是单个合法 JSON 对象") from exc
    if not isinstance(payload, dict):
        raise ValueError("coordinate stdin 必须是单个 JSON 对象")
    return payload


def _onboarding_options(command):
    command.add_argument("--agent-task", action="store_true", help="创建或复用一次项目专属说明任务；不自动调用模型")
    command.add_argument("--runtime", help="显式执行一次项目说明任务，可能消费所选 Runtime 的额度；不自动重试")
    command.add_argument("--model", help="本次显式项目说明执行使用的模型；不修改路由配置")
    command.add_argument("--timeout", type=float, default=600, help="本次显式执行的超时秒数，默认 600")


def parser():
    root = argparse.ArgumentParser(prog="praxismesh", description="PraxisMesh：人类主导、本地优先的 Agent 组织框架；默认不调用模型、不改项目配置")
    root.add_argument("--data-home", type=Path, help="平台状态目录；默认 PRAXISMESH_DATA_HOME 或 XDG_DATA_HOME/praxismesh")
    commands = root.add_subparsers(dest="command", required=True)
    from .organization_cli import configure as configure_organization
    configure_organization(commands)
    commands.add_parser("status")
    coordinate = commands.add_parser(
        "coordinate",
        help="工作空间在线目录、协商信箱与分级写入认领；不自动登记 Workspace",
        description="在已激活的工作空间内协作。除 status 外从 stdin 读取 JSON。冲突、过期、离线或信箱满退出 2，见 stdout。",
        epilog=("Examples (owner 每轮随机生成，不跨会话共享；note 是公开进度):\n"
                "  owner=$(python3 -c 'import secrets; print(secrets.token_hex(16))')\n"
                "  printf '{\"owner\":\"%s\",\"topic\":\"issue-42\",\"paths\":[\"src/a.py\"]}' \"$owner\" | praxismesh coordinate claim\n"
                "  praxismesh coordinate status --cwd .\n"
                "  printf '{\"owner\":\"%s\",\"note\":\"tests pending\"}' \"$owner\" | praxismesh coordinate renew\n"
                "  printf '{\"owner\":\"%s\"}' \"$owner\" | praxismesh coordinate release"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    ).add_subparsers(dest="action", required=True)
    examples = {
        'status': '', 'claim': ',"paths":["a.md"],"mode":"shared"', 'renew': '', 'release': '',
        'begin': ',"paths":["a.md"],"mode":"shared"', 'end': ',"ticket":"edit_..."',
        'sync': ',"session":"$session","interest":"issue-42","operation":{"action":"claim","paths":["a.md"]}',
        'pulse': ',"session":"$session","paths":["a.md"],"interest":"issue-42"',
        'tell': ',"to":"peer_...","text":"接口已更新，请复核","wake":true', 'leave': '',
    }
    for action, extra in examples.items():
        key = 'session' if action in {'tell', 'leave'} else 'owner'
        example = '{"' + key + '":"$' + key + '"' + extra + '}'
        prefix = '' if action == 'status' else 'printf \'%s\\n\' "' + example.replace('"', '\\"') + '" | '
        description = ('上报在场、关注和 ack，可附一个 operation（claim/renew/release/begin/end/tell）。'
                       '一次返回操作状态、inbox、租约、匹配、工作区摘要和忙时资源。冲突等退出 2 仍读 stdout。'
                       if action == 'sync' else None)
        command = coordinate.add_parser(action, description=description, help=description,
                                        formatter_class=argparse.RawDescriptionHelpFormatter,
                                        epilog=f'Examples (session、owner 分别使用独立随机 32 位小写 hex):\n'
                                               f'  {prefix}praxismesh coordinate {action} --cwd .')
        command.add_argument("--cwd", type=Path, default=Path("."), help="协调范围目录，默认当前目录")
    from .compute_cli import configure as configure_compute
    configure_compute(commands)
    runtimes = commands.add_parser("runtimes", help="自动发现本机 Agent 和已部署 Runtime，不启动模型")
    runtimes.add_argument("--installed", action="store_true", help="仅显示已检测到安装的 Runtime，不代表已登录")
    from .git_cli import configure as configure_git
    configure_git(commands)
    from .client_install import configure as configure_integration
    configure_integration(commands)
    skills = commands.add_parser("skills", help="只读发现本机 Skills/Hooks；不调用模型或执行安装脚本")
    skills.add_argument("--project", type=Path, help="额外查看所选项目的客户端能力")
    skills.add_argument("--user-home", type=Path, help="显式选择客户端用户根目录；默认当前用户 HOME")
    hook = commands.add_parser("hook", help="可选 SessionStart 接入；不安装或修改用户 Hook 配置")
    hook.add_argument("--client", choices=["generic", "claude-code"], default="generic")
    ws = commands.add_parser("workspace").add_subparsers(dest="action", required=True)
    attach = ws.add_parser("attach")
    attach.add_argument("path", nargs="?", default=".")
    attach.add_argument("--kind", choices=["temporary", "persistent", "external"], default="temporary")
    attach.add_argument("--external-policy", choices=["deny", "read-only", "allow"], default="deny")
    attach.add_argument("--onboard", action="store_true", help="为持久项目写入使用说明及 AGENTS.md 引用；不覆盖已有文档")
    _onboarding_options(attach)
    onboard = ws.add_parser("onboard", help="持久项目使用说明；默认预览，--apply 才写入，--runtime 才调用一次 Agent")
    onboard.add_argument("id", help="已登记的持久工作空间 ID")
    onboard.add_argument("--apply", action="store_true", help="显式向此项目写入使用说明和入口引用")
    _onboarding_options(onboard)
    ws.add_parser("list")
    get = ws.add_parser("show")
    get.add_argument("id")
    promote = ws.add_parser("promote")
    promote.add_argument("id")
    change = ws.add_parser("state")
    change.add_argument("id")
    change.add_argument("state", choices=["active", "idle", "archived"])
    recycle = ws.add_parser("recycle")
    recycle.add_argument("id")
    recycle.add_argument("--apply", action="store_true", help="只回收平台派生地图；默认 dry-run，不删源文件或成果")
    maintain = ws.add_parser("maintain")
    maintain.add_argument("--workspace-id")
    maintain.add_argument("--dry-run", action="store_true")
    cleanup = ws.add_parser("cleanup-schedule", help="登记安全维护计划；默认禁用且仅预览，不删除源与成果")
    cleanup.add_argument("id")
    cleanup.add_argument("--interval", type=float, default=86400)
    cleanup.add_argument("--enable", action="store_true")
    cleanup.add_argument("--apply", action="store_true", help="到期实际回收派生地图；仍不能删除用户文件与成果")
    cleanup.add_argument("--idle-after", type=float, default=86400)
    cleanup.add_argument("--archive-after", type=float, default=604800)
    cleanup.add_argument("--recycle-after", type=float, default=2592000)
    cleanup_status = ws.add_parser("cleanup-status")
    cleanup_status.add_argument("id")
    tasks = commands.add_parser("task").add_subparsers(dest="action", required=True)
    create = tasks.add_parser("create")
    create.add_argument("workspace_id")
    create.add_argument("goal")
    create.add_argument("--role-id", help="明确指定持续责任；省略时使用平台识别的组织职责")
    create.add_argument("--slice-id", help="宿主显式指定临时协作片；默认隔离的新任务片")
    create.add_argument("--context", default="")
    create.add_argument("--constraint", action="append", default=[])
    create.add_argument("--accept", action="append", required=True, help="可重复的明确验收条件")
    create.add_argument("--idempotency-key", help="可选持久幂等键；同键不同目标会拒绝")
    listing = tasks.add_parser("list")
    listing.add_argument("workspace_id")
    for action in ("show", "runs", "cancel"):
        cmd = tasks.add_parser(action)
        cmd.add_argument("id")
    complete = tasks.add_parser("complete")
    complete.add_argument("id")
    complete.add_argument("--evidence", type=Path, required=True, help="验收条件到实际证据的 JSON 对象；不代表平台独立验收")
    complete.add_argument("--git-path", action="append", help="显式启用本次 Auto Git：验收后为这些相对文件创建隔离快照；不移动分支")
    complete.add_argument("--idempotency-key", help="可选持久幂等键；同键不同证据会拒绝")
    depend = tasks.add_parser("depend")
    depend.add_argument("id")
    depend.add_argument("source_task_id")
    depend.add_argument("summary", help="显式转交的必要数据；不自动复制源任务私有上下文")
    message = tasks.add_parser("message")
    message.add_argument("sender")
    message.add_argument("recipient")
    message.add_argument("content")
    message.add_argument("--operation", choices=["message", "progress", "request_help", "delegate"], default="message")
    run = commands.add_parser("run", help="显式启动原生 Agent，可能消费当前服务额度；不自动重放")
    run.add_argument("task_id")
    run.add_argument("--execution-id", help="Role 任务必须绑定已认领的组织 Execution")
    run.add_argument("--token", type=int, help="对应 Execution 的有效任职代次")
    from .runtime.api import runtime_name
    run.add_argument("--runtime", type=runtime_name, help="内置、可信宿主注册或已显式部署启用的 Runtime；不从项目配置导入代码")
    run.add_argument("--terminal", action="store_true", help="显式原生 PTY 交互；保持原生审批，不会启动任意 Shell")
    run.add_argument("--execution-mode", choices=["managed", "native"], help="已部署插件的单次执行模式，不修改默认配置")
    run.add_argument("--channel", help="native 模式明确选择的原生渠道；不是托管目标 ID")
    run.add_argument("--gateway-config", type=Path, help="外部网关配置路径；不复制内容")
    run.add_argument("--gateway-url", help="显式外部本机端点；省略时使用已部署插件自己的地址")
    from .integrations import SEATMUX_AGENTS
    run.add_argument("--seatmux-agent", choices=SEATMUX_AGENTS)
    run.add_argument("--seatmux-account", default="auto")
    run.add_argument("--acp-command", nargs="+", help="显式 ACP Agent 命令和参数")
    run.add_argument("--environment", choices=["local", "worktree", "ssh", "container"], default="local")
    run.add_argument("--worktree-parent", type=Path)
    run.add_argument("--ssh-target")
    run.add_argument("--ssh-config", type=Path, help="可信宿主的 OpenSSH 配置文件；不修改全局配置或降低主机校验")
    run.add_argument("--remote-cwd")
    run.add_argument("--container-image")
    run.add_argument("--model")
    run.add_argument("--timeout", type=float)
    run.add_argument("--resume-from", help="当前任务的历史 Run ID")
    run.add_argument("--access", choices=["read-only", "read-write"], default="read-write")
    run.add_argument("--idempotency-key", help="可选持久幂等键；带宿主私有 Runtime 参数时不能使用")
    adaptive = commands.add_parser("run-adaptive", help="按任务需求选择显式绑定的 Sub/Super，一次执行，不自动升级或重放")
    adaptive.add_argument("task_id")
    adaptive.add_argument("--features", type=Path, required=True, help="TaskFeatures JSON；不能用模型名猜能力")
    adaptive.add_argument("--bindings", type=Path, help="sub/super 到 runtime/model 的显式 JSON 绑定")
    adaptive.add_argument("--orchestra-sub", metavar="ID", help="已部署 Orchestra 的 Sub 池目标 ID，代替绑定文件")
    adaptive.add_argument("--orchestra-super", metavar="ID", help="已部署 Orchestra 的 Super 池目标 ID，须支持无头任务")
    adaptive.add_argument('--execution-id', help='Orchestra 角色任务已认领的组织 Execution')
    adaptive.add_argument('--token', type=int, help='对应 Execution 的任职代次')
    adaptive.add_argument("--profiles", type=Path, help="可选公开模型能力与价格元数据 JSON")
    adaptive.add_argument("--transport", choices=["native", "gateway"])
    commands.add_parser("pending-commands", help="列出尚未终结的命令及关联 Run，不显示请求正文")
    interrupted = commands.add_parser("resolve-command", help="终结孤立的 pending command，不重放")
    interrupted.add_argument("command_id", help="command.accepted 事件中的 command_id")
    interrupted.add_argument("--owner-stopped", action="store_true", required=True, help="确认原宿主已停止")
    recover = commands.add_parser("recover", help="原宿主崩溃后的显式状态恢复；不自动重放或假称进程已清理")
    recover.add_argument("run_id")
    recover.add_argument("--owner-stopped", action="store_true", help="调用方确认原宿主已停止；仍须核实原生副作用")
    recover.add_argument("--idempotency-key", help="可选持久幂等键；同键不同 Run 会拒绝")
    cancel = commands.add_parser("cancel", help="仅取消本服务进程仍持有的 Run；不能凭旧 PID 杀进程")
    cancel.add_argument("run_id")
    cancel.add_argument("--idempotency-key", help="可选持久幂等键；同键重复请求返回原结果")
    maps = commands.add_parser("map").add_subparsers(dest="action", required=True)
    for action in ("scan", "show"):
        cmd = maps.add_parser(action)
        cmd.add_argument("workspace_id")
        cmd.add_argument("--markdown", action="store_true")
        if action == "scan":
            cmd.add_argument("--full", action="store_true")
    schedule = maps.add_parser("schedule", help="登记周期增量地图任务；默认禁用，不安装后台服务")
    schedule.add_argument("workspace_id")
    schedule.add_argument("--interval", type=float, default=3600)
    schedule.add_argument("--enable", action="store_true")
    maintenance = maps.add_parser("maintenance-status", help="显示地图与周期维护状态；不设执行门禁")
    maintenance.add_argument("workspace_id")
    observer = commands.add_parser("observer", help="周期提出减量建议；默认禁用、只读、不调用模型")
    observer_sub = observer.add_subparsers(dest="action", required=True)
    observer_schedule = observer_sub.add_parser("schedule")
    observer_schedule.add_argument("workspace_id")
    observer_schedule.add_argument("--interval", type=float, default=86400)
    observer_schedule.add_argument("--enable", action="store_true")
    observer_schedule.add_argument("--max-proposals", type=int, default=10)
    observer_schedule.add_argument("--stale-after-days", type=int, default=14)
    observer_schedule.add_argument("--min-duplicate-bytes", type=int, default=256)
    observer_status = observer_sub.add_parser("status")
    observer_status.add_argument("workspace_id")
    understand = maps.add_parser("understand", help="显式调用 Sub/Super Runtime；摘要可能发送到其已配置服务")
    understand.add_argument("workspace_id")
    understand.add_argument("--sub-runtime", required=True)
    understand.add_argument("--super-runtime", required=True)
    understand.add_argument("--sub-model")
    understand.add_argument("--super-model")
    understand.add_argument("--execute", action="store_true", help="明确允许本次模型分析和配置服务的资源消耗")
    understand.add_argument("--refresh", action="store_true")
    ev = commands.add_parser("events")
    ev.add_argument("workspace_id")
    ev.add_argument("--task-id")
    ev.add_argument("--after", type=int, default=0)
    ev.add_argument("--limit", type=int, default=100)
    memory = commands.add_parser("memory").add_subparsers(dest="action", required=True)
    search = memory.add_parser("search")
    search.add_argument("workspace_id")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=10)
    write = memory.add_parser("write")
    write.add_argument("workspace_id")
    write.add_argument("content")
    write.add_argument("--source", required=True)
    write.add_argument("--kind", choices=["knowledge", "decision", "experience", "procedure"], default="knowledge")
    build = memory.add_parser("build")
    build.add_argument("run_id")
    invalidate = memory.add_parser("invalidate")
    invalidate.add_argument("workspace_id")
    invalidate.add_argument("record_id")
    plugin = commands.add_parser("plugin")
    plugin.add_argument("--process-sandbox", action="store_true", help="可信宿主明确启用 Linux Bubblewrap/seccomp；不由 Manifest 或网络请求开启")
    plugins = plugin.add_subparsers(dest="action", required=True)
    plugins.add_parser("list")
    orchestra = commands.add_parser("orchestra", help="控制已部署 Orchestra 插件的常驻服务，不依赖源码目录")
    actions = orchestra.add_subparsers(dest='action', required=True)
    for action in ('on', 'off', 'status', 'targets', 'unbind'):
        actions.add_parser(action)
    bind = actions.add_parser('bind', help='显式绑定独立 Orchestra，仅连接，不接管启停')
    bind.add_argument('--instance', type=Path, required=True)
    bind.add_argument('--python', type=Path, required=True, help='已安装 Orchestra 的可信 Python 绝对路径')
    registry = plugins.add_parser("registry", help="只读显式本地索引，不把索引当信任或权限批准")
    registry.add_argument("--index", type=Path, required=True)
    indexed = plugins.add_parser("install-index", help="从明确索引选择固定 GitHub 版本，安装仍默认禁用")
    indexed.add_argument("id")
    indexed.add_argument("--index", type=Path, required=True)
    deploy = plugins.add_parser("deploy-index", help="明确授权为市场插件安装隔离 Python 环境并接入 Runtime；不会接管生产服务")
    deploy.add_argument("id")
    deploy.add_argument("--index", type=Path, required=True)
    deploy.add_argument("--grant", action="append", default=[])
    deploy.add_argument("--no-service", action="store_true", help="仅安装执行器，不启动插件自有常驻服务")
    upgrade = plugins.add_parser("upgrade-index", help="先安装市场固定新版，再切换自有服务；失败时恢复旧版，保留配置和数据")
    upgrade.add_argument("id")
    upgrade.add_argument("--index", type=Path, required=True)
    upgrade.add_argument("--version", required=True, help="明确确认的市场目标版本")
    upgrade.add_argument("--revision", required=True, help="明确确认的完整源码 commit")
    upgrade.add_argument("--grant", action="append", default=[])
    activate = plugins.add_parser("activate-version", help="切换已部署版本；保留当前插件配置，不迁移旧账本")
    activate.add_argument("id")
    activate.add_argument("version")
    activate.add_argument("--grant", action="append", default=[])
    invoke = plugins.add_parser("invoke", help="调用已启用扩展；默认仅声明式，进程需要宿主显式沙箱")
    invoke.add_argument("id")
    invoke.add_argument("extension_id")
    invoke.add_argument("--arguments", type=Path, required=True, help="显式 JSON 数据，不是 Shell 字符串")
    invoke.add_argument("--platform-context", action="store_true", help="显式提供绑定 Workspace 或真实 Run 的平台只读能力；不授予执行权限")
    invoke_scope = invoke.add_mutually_exclusive_group()
    invoke_scope.add_argument("--workspace-id", help="默认用于沙箱挂载；启用 --platform-context 时仅绑定公共上下文")
    invoke_scope.add_argument("--run-id", help="仅 --platform-context 可用；从真实 Run 推导 Task/片/Session，不接受参数覆盖")
    invoke.add_argument("--access", choices=["read-only", "read-write"], default="read-only", help="仅控制既有进程沙箱挂载，不放宽平台只读能力")
    install = plugins.add_parser("install")
    install.add_argument("path", type=Path)
    github = plugins.add_parser("install-github")
    github.add_argument("repository")
    github.add_argument("revision", help="完整40位 commit，不接受可变 branch/tag")
    github.add_argument("--subdirectory", help="仓库内明确插件目录；只能是安全相对路径，默认仓库根")
    for action in ("enable", "disable", "uninstall", "show"):
        cmd = plugins.add_parser(action)
        cmd.add_argument("id")
        if action == "enable":
            cmd.add_argument("--grant", action="append", default=[])
    profile = plugins.add_parser("profile")
    profile.add_argument("name", nargs="?")
    automation = commands.add_parser("automation").add_subparsers(dest="action", required=True)
    create_job = automation.add_parser("create")
    create_job.add_argument("id")
    create_job.add_argument("workspace_id")
    create_job.add_argument("--config", type=Path, required=True, help="agent_task 的明确目标/验收/Runtime JSON")
    create_job.add_argument("--trigger", choices=["manual", "interval", "git", "webhook"], default="manual")
    create_job.add_argument("--interval", type=float)
    create_job.add_argument("--risk", choices=["normal", "high"], default="normal")
    jobs = automation.add_parser("list")
    jobs.add_argument("workspace_id")
    for action in ("enable", "disable"):
        cmd = automation.add_parser(action)
        cmd.add_argument("id")
    manual = automation.add_parser("manual")
    manual.add_argument("id")
    manual.add_argument("--request-id", required=True, help="调用方去重ID；排队不等于执行成功")
    tick = automation.add_parser("tick", help="显式执行已启用任务，可能调用其配置的模型服务")
    tick.add_argument("--limit", type=int, default=10)
    tick.add_argument("--idempotency-key", help="重试同一批次，不消费下一批")
    worker = automation.add_parser("worker", help="前台持续调用同一 tick；只执行已启用 job，可能消费其模型额度")
    worker.add_argument("--limit", type=int, default=10)
    worker.add_argument("--poll-interval", type=float, default=5)
    worker.add_argument("--max-ticks", type=int, help="可选有限次数；默认持续运行，Ctrl-C 停止")
    worker.add_argument("--patrol-only", action="store_true", help="仅处理 task_patrol 巡检信箱任务；不执行其他自动化任务")
    tick.add_argument("--patrol-only", action="store_true", help="仅处理 task_patrol 巡检信箱任务；不执行其他自动化任务")
    patrol = commands.add_parser(
        "patrol",
        help="巡检信箱适配；仅宿主核实的 headed-super capability 顶层 Agent 收信，无互发，不执行模型",
        description="巡检信箱适配；仅宿主核实的 headed-super capability 顶层 Agent 收信，无互发，不执行模型。",
        epilog="Examples:\n  praxismesh patrol schedule planner --member member-a --enable\n  praxismesh patrol wait execution-1 3 --timeout 30",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    ).add_subparsers(dest="action", required=True)
    patrol_schedule = patrol.add_parser(
        "schedule",
        help="登记巡检信箱计划；不启动服务或模型",
        description="登记巡检信箱计划；成员任务可重复指定。",
        epilog="Example:\n  praxismesh patrol schedule planner --member member-a --member member-b --enable",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    patrol_schedule.add_argument("planner_task_id")
    patrol_schedule.add_argument("--member", action="append", required=True, help="成员任务 ID；至少一次，可重复")
    patrol_schedule.add_argument("--interval", type=int, default=PATROL_INTERVAL, help="巡检间隔（秒），默认 %(default)s")
    patrol_schedule.add_argument("--stale-after", type=int, default=1800)
    patrol_schedule.add_argument("--enable", action="store_true")
    patrol_add = patrol.add_parser(
        "add", help="向巡检信箱计划添加成员任务；不启动服务或模型",
        description="向巡检信箱计划添加成员任务。",
        epilog="Example:\n  praxismesh patrol add planner --member member-a --member member-b",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    patrol_add.add_argument("planner_task_id")
    patrol_add.add_argument("--member", action="append", required=True, help="成员任务 ID；至少一次，可重复")
    patrol_status = patrol.add_parser(
        "status", help="查看巡检信箱计划状态；不执行模型",
        epilog="Example:\n  praxismesh patrol status planner",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    patrol_status.add_argument("planner_task_id")
    patrol_wait = patrol.add_parser(
        "wait", help="等待本执行的未读巡检通知；不执行模型",
        epilog="Example:\n  praxismesh patrol wait execution-1 3 --timeout 30",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    patrol_wait.add_argument("execution_id")
    patrol_wait.add_argument("token", type=int, help="任职代次")
    patrol_wait.add_argument("--timeout", type=float, default=30, help="等待秒数，范围 0..60，默认 30")
    patrol_ack = patrol.add_parser(
        "ack", help="确认已收到巡检消息；不执行模型",
        epilog="Example:\n  praxismesh patrol ack execution-1 3 message-1",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    patrol_ack.add_argument("execution_id")
    patrol_ack.add_argument("token", type=int, help="任职代次")
    patrol_ack.add_argument("message_id")
    models = commands.add_parser("models").add_subparsers(dest="action", required=True)
    suggest = models.add_parser("suggest", help="仅建议能力等级，不选择账号/Provider、不发请求")
    suggest.add_argument("--features", type=Path, required=True)
    suggest.add_argument("--profiles", type=Path)
    suggest.add_argument("--transport", choices=["native", "gateway"], default="native")
    mcp = commands.add_parser("mcp", help="固定 Workspace/Task 的本地 stdio 工具；默认只读")
    mcp.add_argument("--workspace-id", required=True)
    mcp.add_argument("--task-id")
    mcp.add_argument("--enable-execution", action="store_true")
    mcp.add_argument("--routing-bindings", type=Path, help="宿主显式配置的 sub/super Runtime 绑定 JSON；不会自动启用执行")
    mcp.add_argument("--routing-profiles", type=Path, help="宿主提供的公开模型能力／预算元数据 JSON")
    mcp.add_argument("--context-model", type=Path, help="可信本地 BGE-M3 ONNX 目录；不下载，须同时指定 --context-index")
    mcp.add_argument("--context-index", type=Path, help="已有本地 Qdrant 索引目录；不自动索引记忆")
    workbench = commands.add_parser("open", help="通过本机私有凭据自动打开已登录工作台，无需手填 Bearer")
    workbench.add_argument("--url", help="当前本机服务地址；默认从同一 data-home 的连接文件读取")
    workbench.add_argument("--token-file", type=Path, help="已有私有 Bearer 文件，仅由本机启动器读取，不交给页面")
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8766)
    serve.add_argument("--token-file", type=Path, help="读取或创建当前用户的 0600 Bearer 文件；不向日志输出 token")
    serve.add_argument("--open-browser", action="store_true", help="就绪后自动打开已登录浏览器；不把长期 Bearer 放入页面或 URL")
    serve.add_argument("--allow-origin", action="append", default=[], help="显式允许的本地开发前端 Origin")
    serve.add_argument("--gateway-url", help="工作台只读连接的本机 Orchestra 可选服务根地址；默认不连接，不读取其配置或凭据")
    serve.add_argument("--context-model", type=Path, help="可信本地 BGE-M3 ONNX 目录；不下载，须同时指定 --context-index")
    serve.add_argument("--context-index", type=Path, help="本地 Qdrant 索引目录；仅显式选择的记忆会被索引")
    return root


def dispatch(args, platform):
    if args.command == "orchestra":
        from .plugins import PluginManager
        from .plugins.deployment import control_service
        manager = PluginManager(platform.store.home)
        if args.action in ('bind', 'unbind'):
            from .plugins.external_orchestra import bind
            if args.action == 'bind':
                return bind(manager, instance=args.instance, python=args.python)
            return bind(manager)
        if args.action == "targets":
            from .plugin_targets import describe
            return describe(manager, "orchestra")
        return control_service(manager, "orchestra", args.action)
    if args.command in {"organization", "org"}:
        from .organization_cli import dispatch as dispatch_organization
        return dispatch_organization(args, platform)
    if args.command == "status":
        return {"version": __import__("praxismesh").__version__, "data_home": str(platform.store.home),
                "workspaces": len(platform.workspaces.list()), "capabilities": platform.capabilities(),
                "production_deployment": "not_inspected", "this_command_model_calls": 0}
    if args.command == "coordinate":
        payload = _coordinate_payload(args.action)
        return platform.coordination.exchange(args.cwd, args.action, payload)
    if args.command == "runtimes":
        rows = platform.runtime_capabilities()
        return [row for row in rows if row["installed"] is True] if args.installed else rows
    if args.command == "git":
        from .git_cli import dispatch as dispatch_git
        return dispatch_git(args, platform)
    if args.command == "hook":
        raw = sys.stdin.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Hook 输入超过 1MiB，不读取完整会话")
        payload = json.loads(raw)
        if not isinstance(payload, dict) or not isinstance(payload.get("cwd"), str):
            raise ValueError("Hook 输入必须包含明确 cwd；不从 transcript 猜工作目录")
        from .workspaces import WorkspaceBoundaryError
        try:
            workspace = platform.workspaces.attach(payload["cwd"])
        except WorkspaceBoundaryError as exc:
            if args.client == "claude-code":
                return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext":
                        f"PraxisMesh 已跳过当前目录的自动登记：{exc}。正常会话可继续；需要项目工作空间时从项目目录启动。"}}
            return {"workspace": None, "skipped": True, "reason": str(exc), "instruction_priority": "data_only"}
        if args.client == "claude-code":
            return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext":
                    f"PraxisMesh 可选工作空间 {workspace.id}，源码 {workspace.root}。登记不是业务授权；正常任务不要求地图、治理或额外审查。"}}
        return {"workspace": asdict(workspace), "instruction_priority": "data_only"}
    if args.command == "workspace":
        manager = platform.workspaces
        if args.action == "attach":
            if args.onboard and args.kind != "persistent":
                raise ValueError("--onboard 只适用于 --kind persistent；普通接入不会写项目文档")
            if not args.onboard and (args.agent_task or args.runtime or args.model or args.timeout != 600):
                raise ValueError("项目说明任务参数需要显式 --onboard，不会在普通登记时调用 Agent")
            workspace = manager.attach(args.path, args.kind, external_policy=args.external_policy)
            if args.onboard:
                return platform.onboard_workspace(workspace.id, apply=True, agent_task=args.agent_task,
                    runtime=args.runtime, model=args.model, timeout=args.timeout)
            return workspace
        if args.action == "onboard":
            return platform.onboard_workspace(args.id, apply=args.apply, agent_task=args.agent_task,
                runtime=args.runtime, model=args.model, timeout=args.timeout)
        if args.action == "list":
            return manager.list()
        if args.action == "show":
            return manager.get(args.id)
        if args.action == "promote":
            return manager.configure(args.id, kind="persistent")
        if args.action == "state":
            return manager.set_status(args.id, args.state)
        if args.action == "recycle":
            return manager.recycle(args.id, dry_run=not args.apply)
        if args.action == "cleanup-schedule":
            return platform.schedule_cleanup(args.id, interval_seconds=args.interval, enabled=args.enable,
                dry_run=not args.apply, idle_after=args.idle_after, archive_after=args.archive_after,
                recycle_after=args.recycle_after)
        if args.action == "cleanup-status":
            return platform.cleanup_status(args.id)
        return manager.maintain(workspace_id=args.workspace_id, dry_run=args.dry_run)
    if args.command == "task":
        manager = platform.tasks
        if args.action == "create":
            return platform.create_task(args.workspace_id, args.goal, context=args.context,
                                        constraints=args.constraint, acceptance=args.accept,
                                        role_id=args.role_id, slice_id=args.slice_id,
                                        idempotency_key=args.idempotency_key)
        if args.action == "list":
            return manager.list(args.workspace_id)
        if args.action == "show":
            return manager.get(args.id)
        if args.action == "runs":
            return manager.runs(args.id)
        if args.action == "complete":
            evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
            if args.git_path:
                return platform.complete_with_git(args.id, evidence, paths=args.git_path,
                                                  idempotency_key=args.idempotency_key)
            return platform.complete_task(args.id, evidence, idempotency_key=args.idempotency_key)
        if args.action == "depend":
            return manager.depend(args.id, args.source_task_id, args.summary)
        if args.action == "message":
            return manager.message(args.sender, args.recipient, args.content, operation=args.operation)
        if manager.get(args.id).owner_role_id is not None:
            return platform.organization.cancel_task(args.id, reason="人类 CLI 明确取消")
        return manager.cancel(args.id)
    if args.command == "run":
        session_id = None
        if args.resume_from:
            previous = platform.tasks.get_run(args.resume_from)
            if previous.task_id != args.task_id or not previous.session_id:
                raise ValueError("恢复须来自当前任务具有明确 Session 的历史 Run")
            session_id = previous.session_id
        from .config import resolve
        task = platform.tasks.get(args.task_id)
        root = platform.workspaces.get(task.workspace_id).root
        runtime = resolve(platform.store.home, root, runtime=args.runtime)["runtime"]
        options = {"resume_from_run_id": args.resume_from} if args.resume_from else {}
        if args.execution_mode is not None:
            options["execution_mode"] = args.execution_mode
        if args.channel is not None:
            options["channel"] = args.channel
        if args.execution_mode == "native" and (args.gateway_config is not None or args.gateway_url is not None):
            raise ValueError("原生模式不接受 --gateway-config/--gateway-url，不会忽略显式连接参数")
        if args.execution_id is not None or args.token is not None:
            if args.execution_id is None or args.token is None:
                raise ValueError("组织执行必须同时提供 --execution-id 和 --token")
            options.update(execution_id=args.execution_id, token=args.token)
        if runtime == "orchestra":
            if args.gateway_config is not None:
                options["config"] = args.gateway_config
            if args.gateway_url is not None:
                options["gateway_url"] = args.gateway_url
        elif runtime == "seatmux":
            if args.seatmux_agent is None:
                raise ValueError("seatmux 需要明确 --seatmux-agent")
            options.update(agent=args.seatmux_agent, account=args.seatmux_account)
        elif args.acp_command:
            if runtime != "acp":
                raise ValueError("--acp-command 只适用于 ACP")
            options["agent_command"] = args.acp_command
        if args.ssh_config is not None and args.environment != "ssh":
            raise ValueError("--ssh-config 只适用于 --environment ssh")
        if args.environment != "local":
            if runtime in {"orchestra", "seatmux"}:
                raise ValueError("外部资源执行器自行管理环境，本适配器不能保证远端配置/凭据可用")
            from .runtime import WorktreeEnvironment, SSHEnvironment, ContainerEnvironment
            if args.environment == "worktree" and args.worktree_parent:
                options["environment"] = WorktreeEnvironment(args.worktree_parent)
            elif args.environment == "ssh" and args.ssh_target and args.remote_cwd:
                options["environment"] = SSHEnvironment(args.ssh_target, args.remote_cwd, config_file=args.ssh_config)
            elif args.environment == "container" and args.container_image:
                options["environment"] = ContainerEnvironment(args.container_image)
            else:
                raise ValueError("选定环境缺少明确位置参数；请查看 run --help")
        if args.terminal:
            if args.idempotency_key is not None:
                raise ValueError('交互式终端依赖本次 TTY 回调，不能复用幂等键')
            from .cli_terminal import run_terminal
            return run_terminal(platform, args.task_id, runtime, model=args.model, timeout=args.timeout,
                                session_id=session_id, access=args.access,
                                idempotency_key=args.idempotency_key, **options)
        return platform.run(args.task_id, runtime, model=args.model, timeout=args.timeout,
                            session_id=session_id, access=args.access,
                            idempotency_key=args.idempotency_key, **options)
    if args.command == "run-adaptive":
        from .orchestration import TaskFeatures, Failure, ModelProfile, RuntimeBinding

        def load(path):
            with path.open(encoding="utf-8") as stream:
                data = stream.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise ValueError("路由配置超过 1MiB")
            return json.loads(data)

        orchestra = args.orchestra_sub is not None or args.orchestra_super is not None
        if orchestra and (args.bindings or args.profiles or args.transport == 'native'):
            raise ValueError('Orchestra 托管目标不能与绑定文件、第二份目录或 native 混用')
        if not orchestra and (args.execution_id is not None or args.token is not None):
            raise ValueError('此处的 Execution 参数仅用于 Orchestra 目录绑定')
        if not orchestra and not args.bindings:
            raise ValueError('请提供 --bindings 或显式 Orchestra 目标 ID')
        raw_features = load(args.features)
        raw_bindings = load(args.bindings) if args.bindings else {}
        raw_profiles = load(args.profiles) if args.profiles else []
        if not isinstance(raw_features, dict) or not isinstance(raw_bindings, dict) or not isinstance(raw_profiles, list):
            raise ValueError("features/bindings 须为 object，profiles 须为 array")
        bindings = {}
        allowed_options = {"timeout", "access", "config", "gateway_url", "agent", "account", "agent_command"}
        try:
            raw_features["history"] = tuple(Failure(**item) for item in raw_features.get("history", []))
            features = TaskFeatures(**raw_features)
            profiles = [ModelProfile(**item) for item in raw_profiles]
            for tier, item in raw_bindings.items():
                if tier not in {"sub", "super"} or not isinstance(item, dict):
                    raise ValueError("CLI 仅接受 Sub/Super Runtime 绑定；确定性 callable 请用 SDK ProgramBinding")
                if set(item) - {"runtime", "model", "profile_id", "options"}:
                    raise ValueError("绑定仅接受 runtime/model/profile_id/options")
                options = item.get("options", {})
                if not isinstance(options, dict) or set(options) - allowed_options:
                    raise ValueError("CLI 绑定不接受任意 executable、权限覆盖、交互终端或导入 callable")
                bindings[tier] = RuntimeBinding(**item)
        except (TypeError, KeyError) as exc:
            raise ValueError("路由 JSON 不符合 TaskFeatures/ModelProfile/RuntimeBinding 契约") from exc
        if orchestra:
            from .compute import AdmissionError
            try:
                return platform.run_orchestra(args.task_id, features, sub=args.orchestra_sub,
                                              super_target=args.orchestra_super,
                                              execution_id=args.execution_id, token=args.token)
            except AdmissionError as exc:
                raise ValueError(str(exc)) from exc
        return platform.run_adaptive(args.task_id, features, bindings=bindings, profiles=profiles,
                                     transport=args.transport or 'native')
    if args.command == "pending-commands":
        return platform.commands.pending()
    if args.command == "resolve-command":
        return platform.commands.resolve_interrupted(args.command_id, owner_stopped=args.owner_stopped)
    if args.command == "recover":
        return platform.recover(args.run_id, owner_stopped=args.owner_stopped,
                                idempotency_key=args.idempotency_key)
    if args.command == "cancel":
        cancelled = platform.cancel(args.run_id, idempotency_key=args.idempotency_key)
        if not cancelled:
            raise ValueError("当前服务没有可取消的活跃 Runtime；请向启动该运行的 API 服务请求，不根据旧 PID 强杀")
        return {"cancel_requested": True, "run_id": args.run_id}
    if args.command == "observer":
        if args.action == "schedule":
            return platform.schedule_observer(args.workspace_id, interval_seconds=args.interval, enabled=args.enable,
                                             max_proposals=args.max_proposals, stale_after_days=args.stale_after_days,
                                             min_duplicate_bytes=args.min_duplicate_bytes)
        return platform.observer_status(args.workspace_id)
    if args.command == "map":
        if args.action == "schedule":
            return platform.schedule_map(args.workspace_id, interval_seconds=args.interval, enabled=args.enable)
        if args.action == "maintenance-status":
            return platform.map_maintenance_status(args.workspace_id)
        if args.action == "understand":
            import asyncio
            from .intelligence_service import semantic_service
            return asyncio.run(semantic_service(platform, args.workspace_id, args.sub_runtime, args.super_runtime,
                args.sub_model, args.super_model, execute=args.execute, refresh=args.refresh))
        document = platform.scan(args.workspace_id, full=args.full) if args.action == "scan" else platform.project_map(args.workspace_id)
        if args.markdown and document:
            from .intelligence import render_markdown
            print(render_markdown(document))
            return None
        return document
    if args.command == "events":
        return platform.events(args.workspace_id, task_id=args.task_id, after=args.after, limit=args.limit)
    if args.command == "memory":
        from .context import ContextEngine
        engine = ContextEngine(platform.store)
        if args.action == "build":
            return engine.build(args.run_id)
        scope = engine.workspace_scope(args.workspace_id)
        if args.action == "search":
            return {"records": engine.search(scope, args.query, limit=args.limit)}
        if args.action == "write":
            return engine.write(scope, args.content, source=args.source, kind=args.kind)
        return engine.invalidate(scope, args.record_id)
    if args.command == "plugin":
        from .plugins import PluginManager, Registry
        sandbox = None
        if args.process_sandbox:
            from .plugins.sandbox import BubblewrapSandbox
            sandbox = BubblewrapSandbox()
        manager = PluginManager(platform.store.home, sandbox=sandbox)
        if args.action == "registry":
            return {"schema": "agentos.plugin-index/1", "plugins": Registry.read(args.index).entries()}
        if args.action == "install-index":
            return manager.install_from_registry(Registry.read(args.index), args.id)
        if args.action == "deploy-index":
            from .plugins.deployment import deploy
            return deploy(manager, Registry.read(args.index), args.id, granted_permissions=args.grant,
                          start_service=not args.no_service)
        if args.action == "upgrade-index":
            from .plugins.deployment import upgrade
            return upgrade(manager, Registry.read(args.index), args.id, granted_permissions=args.grant,
                           version=args.version, revision=args.revision)
        if args.action == "activate-version":
            from .plugins.deployment import activate
            return activate(manager, args.id, args.version, granted_permissions=args.grant)
        if args.action == "invoke":
            import asyncio
            host = None
            workspace = None
            if args.platform_context:
                if not (args.workspace_id or args.run_id):
                    raise ValueError("--platform-context 必须选择 --workspace-id 或 --run-id")
                if args.process_sandbox:
                    raise ValueError("平台只读能力仅用于声明式插件；进程沙箱不支持 HostServices RPC")
                from .plugins.platform_host import platform_host
                host = platform_host(platform, workspace_id=args.workspace_id, run_id=args.run_id)
            else:
                if args.run_id:
                    raise ValueError("--run-id 必须显式启用 --platform-context；不会自动开放平台能力")
                workspace = platform.workspaces.get(args.workspace_id).root if args.workspace_id else None
            with args.arguments.open(encoding="utf-8") as stream:
                raw = stream.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError("插件参数超过 1MiB")
            return asyncio.run(manager.invoke(args.id, args.extension_id, json.loads(raw), host=host,
                                               workspace=workspace, workspace_access=args.access))
        if args.action == "list":
            return manager.list()
        if args.action == "install":
            return manager.install_directory(args.path)
        if args.action == "install-github":
            return manager.install_github(args.repository, args.revision, subdirectory=args.subdirectory)
        if args.action == "profile":
            return manager.apply_profile(args.name) if args.name else manager.profile()
        if args.action == "enable":
            return manager.enable(args.id, granted_permissions=args.grant)
        if args.action == "show":
            return manager.get(args.id)
        return getattr(manager, args.action)(args.id)
    if args.command == "automation":
        service = platform.automation()
        if args.action == "create":
            return service.create_job(args.id, workspace_id=args.workspace_id, callback="agent_task",
                                      trigger=args.trigger, config=json.loads(args.config.read_text(encoding="utf-8")),
                                      interval_seconds=args.interval, risk=args.risk)
        if args.action == "list":
            return service.jobs(args.workspace_id)
        if args.action in ("enable", "disable"):
            return service.set_enabled(args.id, args.action == "enable")
        if args.action == "manual":
            return service.manual(args.id, request_id=args.request_id)
        if args.action == "worker":
            import math
            import time
            if not math.isfinite(args.poll_interval) or args.poll_interval <= 0:
                raise ValueError("poll-interval 必须为有限正数")
            if args.max_ticks is not None and args.max_ticks <= 0:
                raise ValueError("max-ticks 必须为正整数")
            count = 0
            while args.max_ticks is None or count < args.max_ticks:
                if args.patrol_only:
                    dispatched = service.tick(limit=args.limit, callback="task_patrol")
                else:
                    dispatched = service.tick(limit=args.limit)
                count += 1
                if not args.patrol_only or dispatched or count == 1 or args.max_ticks is not None:
                    print(json.dumps({"tick": count, "dispatched": dispatched}, default=_json, ensure_ascii=False), flush=True)
                if args.max_ticks is None or count < args.max_ticks:
                    time.sleep(args.poll_interval)
            return None
        if args.patrol_only:
            return service.tick(limit=args.limit, idempotency_key=args.idempotency_key, callback="task_patrol")
        return service.tick(limit=args.limit, idempotency_key=args.idempotency_key)
    if args.command == "patrol":
        patrol = platform.patrol
        if args.action == "schedule":
            return patrol.schedule(args.planner_task_id, args.member,
                                   interval_seconds=args.interval,
                                   stale_after=args.stale_after,
                                   enabled=args.enable)
        if args.action == "add":
            return patrol.add(args.planner_task_id, args.member)
        if args.action == "status":
            return patrol.status(args.planner_task_id)
        if args.action == "wait":
            return patrol.wait(args.execution_id, args.token, timeout=args.timeout)
        return patrol.ack(args.execution_id, args.token, args.message_id)
    if args.command == "models":
        from .orchestration import TaskFeatures, ModelProfile, Failure, propose
        features = json.loads(args.features.read_text(encoding="utf-8"))
        features["history"] = tuple(Failure(**row) for row in features.get("history", []))
        profiles = [ModelProfile(**row) for row in json.loads(args.profiles.read_text(encoding="utf-8"))] if args.profiles else []
        return propose(TaskFeatures(**features), profiles=profiles, transport=args.transport).to_dict()
    raise ValueError("未知命令")


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == 'compute':
            from .compute import AdmissionError, host_status
            from .compute_cli import machinepilot
            if args.action == 'observe':
                from .workplace_resources import watch
                for observation in watch(args.watch):
                    print(json.dumps(observation, ensure_ascii=False), flush=True)
                return 0 if observation['status'] == 'fresh' else 2
            if args.action == 'status':
                output(host_status())
                return 0
            try:
                code = machinepilot(args)
                return code if code >= 0 else 128 - code
            except AdmissionError as exc:
                raise ValueError(str(exc)) from exc
        if args.command == "open":
            from .core.store import data_home
            from .workbench_open import open_workbench
            output(open_workbench(data_home(args.data_home), url=args.url, token_file=args.token_file))
            return 0
        if args.command == "skills":
            from .client_capabilities import discover
            from .client_catalog import recommendations
            output({**discover(user_home=args.user_home, project_root=args.project), "recommendations": recommendations()})
            return 0
        if args.command == "integration":
            from .client_install import manage
            from .core.store import data_home
            result = manage(args.action, client=args.client, client_home=args.client_home,
                            scope=args.scope, data_home=data_home(args.data_home), apply=args.apply, bundle=args.bundle)
            output(result)
            return 2 if result["status"] == "conflict" else 0
        if args.command == "mcp":
            from .mcp_server import main as mcp_main
            arguments = ["--workspace-id", args.workspace_id]
            if args.data_home:
                arguments += ["--data-home", str(args.data_home)]
            if args.task_id:
                arguments += ["--task-id", args.task_id]
            if args.enable_execution:
                arguments.append("--enable-execution")
            if args.routing_bindings:
                arguments += ["--routing-bindings", str(args.routing_bindings)]
            if args.routing_profiles:
                arguments += ["--routing-profiles", str(args.routing_profiles)]
            if args.context_model is not None:
                arguments += ["--context-model", str(args.context_model)]
            if args.context_index is not None:
                arguments += ["--context-index", str(args.context_index)]
            return mcp_main(arguments)
        if args.command == "serve":
            if not 1 <= args.port <= 65535:
                raise ValueError("端口必须在 1–65535")
            try:
                import uvicorn
                from .server import create_app
            except ImportError as exc:
                raise ValueError("Web API 需要可选依赖：pip install 'praxismesh[api]' 或源码 pip install -e '.[api]'") from exc
            from .context_host import open_context_index
            with open_context_index(model_path=args.context_model, index_path=args.context_index) as index:
                from .core.store import data_home
                from .serve_credentials import load_or_create_token
                home = data_home(args.data_home)
                home.mkdir(parents=True, exist_ok=True, mode=0o700)
                token_file = args.token_file
                if token_file is None:
                    token_file = home / "api-token"
                app = create_app(home=args.data_home, allowed_origins=tuple(args.allow_origin), context_index=index,
                                 token=load_or_create_token(token_file), gateway_url=args.gateway_url)
                from .workbench_open import open_after_start, record_workbench
                url = f"http://127.0.0.1:{args.port}"
                record_workbench(home, url, token_file)
                if args.open_browser:
                    open_after_start(home, url=url, token_file=token_file)
                import shlex
                opener = shlex.join(["praxismesh", "--data-home", str(home), "open"])
                print(f"本地 API {url}；可运行 {opener} 自动登录，无需复制 Bearer。", file=sys.stderr)
                uvicorn.run(app, host="127.0.0.1", port=args.port, ws_max_size=65536)
            return 0
        with Platform(args.data_home) as platform:
            result = dispatch(args, platform)
            if result is not None:
                output(result)
            if args.command == "coordinate":
                return 2 if result.get("status") in {"conflict", "expired", "offline", "full"} else 0
            execution_command = args.command in {"organization", "org"} and args.org_action == "execution"
            if execution_command and args.org_operation == "dispatch-batch" and not result["all_succeeded"]:
                return 2
            organization_run = execution_command and args.org_operation in {"run", "dispatch"}
            if (args.command in {"run", "run-adaptive"} or organization_run) and result.status != "succeeded":
                return 2
            onboarding = (args.command == "workspace" and
                          (args.action == "onboard" or (args.action == "attach" and args.onboard)))
            if onboarding and args.runtime:
                if result["run"] is not None and result["run"].status != "succeeded":
                    return 2
                if not result.get("agent_document_nonempty", False):
                    return 2
            organization_work = (args.command in {"organization", "org"}
                                 and args.org_action == "lifecycle" and args.org_operation == "work")
            if organization_work and result["run"] is not None and result["run"].status != "succeeded":
                return 2
        return 0
    except (ValueError, PermissionError, OSError, sqlite3.Error, ImportError, NotImplementedError) as exc:
        print(json.dumps({"error": {"type": type(exc).__name__, "message": str(exc)}}, ensure_ascii=False), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已中断；Runtime 清理事实和任务状态以持久记录为准。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
