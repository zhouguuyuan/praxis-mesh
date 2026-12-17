#!/usr/bin/env python3
"""无交互安装并以前台进程运行本地实例；stdout 只输出 JSON 状态，日志写 stderr。"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import venv
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

SOURCE = Path(__file__).resolve().parents[1]
MARKER = "praxismesh-bootstrap/1\n"


class BootstrapError(Exception):
    pass


def emit(**value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def interrupted(signum, frame):
    raise KeyboardInterrupt


def run(command, *, cwd=None):
    # 仅管理本次创建的构建进程组，取消或超时不会遗留 npm/pip 子进程。
    child = subprocess.Popen(command, cwd=cwd, stdout=sys.stderr, stderr=sys.stderr,
                             stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        code = child.wait(timeout=900)
        if code:
            raise subprocess.CalledProcessError(code, command)
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()


def claim_prefix(prefix):
    """专有目录标记只防止误接管用户目录；锁防止安装覆盖正在使用的实例。"""
    for path in (prefix, *prefix.parents):
        if path.is_symlink():
            raise BootstrapError(f"实例路径不能经过符号链接：{path}")
    try:
        prefix.mkdir(parents=True, mode=0o700)
    except FileExistsError:
        metadata = prefix.stat()
        if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077):
            raise BootstrapError("已有 prefix 不是当前用户的私有目录；请选择新的空路径")
        marker = prefix / ".praxismesh-bootstrap"
        if marker.is_symlink() or not marker.is_file() or marker.read_bytes() != MARKER.encode():
            raise BootstrapError("拒绝接管未由 bootstrap 创建的目录；请选择新的 prefix")
    else:
        fd = os.open(prefix / ".praxismesh-bootstrap", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(MARKER)
    fd = os.open(prefix / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    lock = os.fdopen(fd, "r+")
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        lock.close()
        raise BootstrapError("实例锁不是普通文件")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        lock.close()
        raise BootstrapError("实例正在安装或前台运行；先停止自己启动的实例，不会自动接管") from exc
    for name in ("venv", "data", "api-token"):
        if (prefix / name).is_symlink():
            lock.close()
            raise BootstrapError(f"拒绝使用符号链接实例文件：{name}")
    return lock


def source_candidate(destination, *, api_only):
    """只复制打包和 UI 所需输入，不复制 .git、安装实例、环境文件或用户状态。"""
    destination.mkdir()
    for name in ("pyproject.toml", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(SOURCE / name, destination / name)
    shutil.copytree(SOURCE / "praxismesh", destination / "praxismesh",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "_web"))
    if api_only:
        return destination
    if not shutil.which("npm"):
        raise BootstrapError("完整工作台需要 Node >=22.12 和 npm；安装它们后重试，或显式 --api-only")
    web = destination / "apps" / "web"
    web.mkdir(parents=True)
    original = SOURCE / "apps" / "web"
    for name in ("package.json", "package-lock.json", "index.html", "tsconfig.json", "vite.config.ts"):
        shutil.copy2(original / name, web / name)
    for name in ("src", "licenses", "public"):
        if (original / name).is_dir():
            shutil.copytree(original / name, web / name)
    run(["npm", "--prefix", str(web), "ci", "--no-audit", "--no-fund"], cwd=destination)
    run(["npm", "--prefix", str(web), "run", "build"], cwd=destination)
    run([sys.executable, "-I", str(SOURCE / "tools" / "prepare_web.py"),
         "--dist", str(web / "dist"), "--package-root", str(destination / "praxismesh")], cwd=destination)
    return destination


def inspect_install(python, data_home):
    result = subprocess.run([str(python), "-I", "-c", """
import json
from importlib.resources import files
from pathlib import Path
import sys
from praxismesh import __version__
from praxismesh.runtime import discover_runtimes
import fastapi, uvicorn
from importlib.util import find_spec
modules = {'mcp': ['mcp'], 'acp': ['acp'], 'plugins': ['packaging'],
           'intelligence': ['tree_sitter', 'tree_sitter_javascript', 'tree_sitter_typescript']}
extras = [key for key, names in modules.items() if all(find_spec(name) for name in names)]
if 'mcp' in extras:
    from mcp.server.fastmcp import FastMCP
if 'acp' in extras:
    from acp import spawn_agent_process
if 'plugins' in extras:
    from packaging.version import Version
if 'intelligence' in extras:
    from praxismesh.intelligence_parsers import SyntaxParsers
    parsers = SyntaxParsers()
    for path in ('test.js', 'test.ts', 'test.tsx'):
        parsers.revision(path)
    if any(item['status'] != 'available' for item in parsers.capabilities().values()):
        raise RuntimeError('JS/TS 解析器加载失败：' + str(parsers.capabilities()))
root = files('praxismesh').joinpath('_web')
available = [row['runtime'] for row in discover_runtimes(Path(sys.argv[1])) if row['installed'] is True]
print(json.dumps({'version': __version__, 'installed_runtimes': available, 'installed_extras': extras,
    'cli': [sys.executable, '-I', '-m', 'praxismesh', '--data-home', sys.argv[1]], 'workbench_bundled':
    root.joinpath('index.html').is_file() and root.joinpath('assets').is_dir()}))
""", str(data_home)], check=True, stdout=subprocess.PIPE, stderr=sys.stderr, text=True, timeout=30)
    return json.loads(result.stdout)


def install(prefix, *, wheel=None, api_only=False):
    environment = prefix / "venv"
    python = environment / "bin" / "python"
    if environment.exists():
        if not (environment / "pyvenv.cfg").is_file() or not python.is_file():
            raise BootstrapError("实例 venv 不完整；保留了现场，请选择新 prefix 后重试")
    else:
        venv.EnvBuilder(with_pip=False).create(environment)
    run([str(python), "-I", "-m", "ensurepip", "--upgrade"], cwd=prefix)
    with tempfile.TemporaryDirectory(prefix="build-", dir=prefix) as scratch:
        candidate = wheel or source_candidate(Path(scratch) / "source", api_only=api_only)
        extras = [] if api_only else ["mcp", "acp", "plugins", "intelligence"]
        requirements = ",".join(["api", *extras])
        run([str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check",
             "--no-input", "--force-reinstall", f"{candidate}[{requirements}]"], cwd=scratch)
    result = inspect_install(python, prefix / "data")
    missing = set(extras).difference(result["installed_extras"])
    if missing:
        raise BootstrapError(f"安装包缺少接入依赖：{sorted(missing)}；请使用匹配版本的安装包")
    if not api_only and not result["workbench_bundled"]:
        raise BootstrapError("安装包不含完整工作台；请选择包含工作台的 wheel，或显式 --api-only")
    return result


def install_skills(prefix, installed, *, hooks=False):
    runtimes = installed.get("installed_runtimes", [])
    if not runtimes:
        installed["client_skills"] = []
        return
    result = subprocess.run([str(prefix / "venv/bin/python"), "-I", "-c", """
import json, sys
from praxismesh.client_install import install_discovered_skills
print(json.dumps(install_discovered_skills(sys.argv[3:], sys.argv[1], hooks=sys.argv[2] == "yes")))
""", str(prefix / "data"), "yes" if hooks else "no", *runtimes], cwd=prefix, check=True, stdout=subprocess.PIPE,
                            stderr=sys.stderr, text=True, timeout=30)
    installed["client_skills"] = json.loads(result.stdout)
    for row in installed["client_skills"]:
        if row["status"] not in {"installed", "unchanged"}:
            print(f"技能未部署：{row['client']}/{row['bundle']}：{row['conflicts']}", file=sys.stderr)


def install_client(prefix, *, client, client_home, scope, bundle="platform"):
    """客户端安装由平台唯一 producer 合并；bootstrap 不另写 settings 或权限。"""
    command = [str(prefix / "venv" / "bin" / "python"), "-I", "-m", "praxismesh",
               "--data-home", str(prefix / "data"), "integration", "install", "--client", client,
               "--client-home", str(client_home), "--scope", scope, "--bundle", bundle, "--apply"]
    result = subprocess.run(command, check=False, cwd=prefix, stdout=subprocess.PIPE, stderr=sys.stderr,
                            text=True, timeout=30)
    try:
        metadata = json.loads(result.stdout)
    except ValueError as exc:
        raise BootstrapError("客户端安装未返回 JSON；检查 stderr，未记为接入成功") from exc
    if result.returncode or metadata.get("status") not in {"installed", "unchanged"}:
        raise BootstrapError(f"客户端接入失败：exit={result.returncode}，status={metadata.get('status')}；"
                             "请用 integration plan/status 检查冲突，不会覆盖其他接入")
    return metadata


def connect_clients(prefix, installed, *, client, client_home, client_scope, auto_skills, hooks):
    if client:
        target = dict(client=client, client_home=client_home, scope=client_scope)
        installed["client"] = install_client(prefix, **target)
        installed["client_skills"] = [installed["client"], install_client(prefix, **target, bundle="skills")]
    elif auto_skills:
        if hooks:
            if "claude-code" not in installed.get("installed_runtimes", []):
                raise BootstrapError("未检测到支持 SessionStart 的 Claude Code；未修改客户端设置")
            install_skills(prefix, installed, hooks=True)
            entry = next((row for row in installed["client_skills"]
                          if row["client"] == "claude-code" and row["bundle"] == "platform"), None)
            if not entry or not entry.get("hook_registered"):
                raise BootstrapError("SessionStart 注册未确认，请检查客户端接入冲突")
            installed["client"] = entry
        else:
            install_skills(prefix, installed)


def connect_project(prefix, installed, project):
    result = subprocess.run([str(prefix / "venv/bin/python"), "-I", "-c", """
import json, sys
from praxismesh.sdk import Platform
from praxismesh.project_onboarding import setup_project
with Platform(sys.argv[1]) as api:
    print(json.dumps(setup_project(api, sys.argv[2])))
""", str(prefix / "data"), str(project)], cwd=prefix, stdout=subprocess.PIPE, stderr=sys.stderr,
                            text=True, timeout=300, check=True)
    report = json.loads(result.stdout)
    if "mcp" in installed["installed_extras"]:
        executable, *args = installed["cli"]
        report["mcp_server"] = {"command": executable, "args": [
            *args, "mcp", "--workspace-id", report["workspace_id"]]}
    installed["project"] = report


def choose_port(port):
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as exc:
            raise BootstrapError(f"端口 {port} 不可用；不会停止已有服务，请选其他 --port（0 表示自动）") from exc
        return probe.getsockname()[1]


def await_ready(child, url, token_file, *, require_web, timeout=30):
    # 回环访问明确绕过代理，不能把本机凭证发送到外部 HTTP 代理。
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise BootstrapError(f"服务在就绪前退出，exit={child.returncode}；检查 stderr，未记为部署成功")
        try:
            token = token_file.read_text(encoding="ascii").strip()
            request = Request(url + "/api/health", headers={"Authorization": "Bearer " + token})
            with opener.open(request, timeout=1) as response:
                health = json.load(response)
            if health.get("status") != "ready" or health.get("database") != "ok":
                raise BootstrapError("健康响应未确认持久库就绪")
            if require_web:
                if not health.get("workbench_bundled"):
                    raise BootstrapError("API 可用但工作台未随包安装；未记为完整部署成功")
                with opener.open(url + "/", timeout=1) as response:
                    if response.status != 200 or "text/html" not in response.headers.get("Content-Type", ""):
                        raise BootstrapError("工作台 HTTP 检查失败")
            return health
        except (OSError, URLError):
            time.sleep(0.1)
    raise BootstrapError("服务 30 秒内未通过认证就绪检查；检查 stderr，不会接管已有服务")


def open_browser(prefix, url):
    command = [str(prefix / "venv" / "bin" / "python"), "-I", "-m", "praxismesh",
               "--data-home", str(prefix / "data"), "open", "--url", url,
               "--token-file", str(prefix / "api-token")]
    result = subprocess.run(command, check=False, cwd=prefix, stdout=subprocess.PIPE, stderr=sys.stderr,
                            text=True, timeout=15)
    if result.returncode:
        raise BootstrapError("无法打开本机浏览器；请在桌面终端使用实例的 praxismesh open，认证不会关闭")
    try:
        metadata = json.loads(result.stdout)
    except ValueError as exc:
        raise BootstrapError("浏览器启动器未返回有效结果") from exc
    if not isinstance(metadata, dict) or metadata.get("opened") is not True:
        raise BootstrapError("浏览器启动器未确认打开；不会输出自动登录成功")
    return metadata


def serve(prefix, port, *, api_only, installed, client=None, client_home=None, client_scope="user",
          open_workbench=False, auto_skills=True, hooks=False):
    port = choose_port(port)
    url = f"http://127.0.0.1:{port}"
    token_file = prefix / "api-token"
    child = subprocess.Popen([str(prefix / "venv" / "bin" / "python"), "-I", "-m", "praxismesh",
                              "--data-home", str(prefix / "data"), "serve", "--port", str(port),
                              "--token-file", str(token_file)], cwd=prefix,
                             stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr)
    try:
        health = await_ready(child, url, token_file, require_web=not api_only)
        if health["version"] != installed["version"]:
            raise BootstrapError("服务版本与独立安装检查不一致；未记为部署成功")
        connect_clients(prefix, installed, client=client, client_home=client_home,
                        client_scope=client_scope, auto_skills=auto_skills, hooks=hooks)
        if open_workbench:
            installed["browser"] = open_browser(prefix, url)
        emit(status="ready", url=url, prefix=str(prefix), data_home=str(prefix / "data"),
             token_file=str(token_file), pid=child.pid, **installed)
        code = child.wait()
        emit(status="stopped" if code == 0 else "error", exit_code=code)
        return code if code >= 0 else 128 - code
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    base = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share")))
    parser.add_argument("--prefix", type=Path, default=base / "praxismesh" / "instances" / "local",
                        help="专有实例目录；拒绝接管未知目录，默认与现有平台 data-home 分离")
    parser.add_argument("--port", type=int, default=0, help="只监听 127.0.0.1；默认自动选择空闲端口")
    parser.add_argument("--wheel", type=Path, help="显式可信的本地发行 wheel；无需 Node，不自动下载发行物")
    parser.add_argument("--api-only", action="store_true", help="显式只安装 Core/API，不要求工作台")
    parser.add_argument("--no-serve", action="store_true", help="只安装验证；输出 installed，不冒充服务 ready")
    parser.add_argument("--open-browser", action="store_true", help="服务就绪后打开本机已登录工作台，无需手填 Bearer")
    parser.add_argument("--project", type=Path, help="登记明确指定的持久项目根、写入使用指南和 AGENTS.md 引用并建立本地地图")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--with-client-hooks", action="store_true", help="保留全部自动技能，并为检测到的 Claude Code 注册 SessionStart")
    target.add_argument("--no-client-skills", action="store_true", help="仅发现，不向当前用户的客户端目录写入技能")
    target.add_argument("--client", choices=["claude-code", "codex"], help="替代自动技能部署，仅为指定目标安装两份技能和受支持的 Hook")
    parser.add_argument("--client-home", type=Path, help="显式用户 HOME 或项目根；producer 自动加 .claude/.agents，--client 必填")
    parser.add_argument("--client-scope", choices=["user", "project"], default="user")
    args = parser.parse_args(argv)
    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        if sys.version_info < (3, 11) or sys.platform != "linux":
            raise BootstrapError("当前 bootstrap 支持 Linux / Python >=3.11；其他系统请按 README 手动安装")
        if args.open_browser and (args.no_serve or args.api_only):
            raise BootstrapError("--open-browser 需要启动包含工作台的服务，不能与 --no-serve 或 --api-only 一起使用")
        if not 0 <= args.port <= 65535:
            raise BootstrapError("端口须在 0–65535")
        if bool(args.client) != bool(args.client_home) or (not args.client and args.client_scope != "user"):
            raise BootstrapError("客户端接入须同时显式指定 --client 与 --client-home；项目作用域另加 --client-scope project")
        client_home = args.client_home.expanduser().absolute() if args.client_home else None
        if client_home is not None and not client_home.is_dir():
            raise BootstrapError("--client-home 须为已存在的用户 HOME 或项目根；不会猜测或创建新的客户端用户")
        prefix = args.prefix.expanduser().absolute()
        project = args.project.expanduser().resolve(strict=True) if args.project else None
        if project is not None and (not project.is_dir() or project in (Path.home(), Path(project.anchor))
                                    or project.is_relative_to(prefix.resolve()) or prefix.resolve().is_relative_to(project)):
            raise BootstrapError("--project 须为独立项目目录，不能是 HOME、文件系统根或与实例重叠")
        wheel = args.wheel.expanduser().absolute() if args.wheel else None
        if wheel and (not wheel.is_file() or wheel.suffix != ".whl"):
            raise BootstrapError("--wheel 须为显式选择的现存可信 .whl 文件")
        if not args.no_serve:
            choose_port(args.port)
        with claim_prefix(prefix):
            installed = install(prefix, wheel=wheel, api_only=args.api_only)
            if project is not None:
                connect_project(prefix, installed, project)
            clients = dict(client=args.client, client_home=client_home, client_scope=args.client_scope,
                           auto_skills=not args.no_client_skills, hooks=args.with_client_hooks)
            if args.no_serve:
                connect_clients(prefix, installed, **clients)
                emit(status="installed", prefix=str(prefix), data_home=str(prefix / "data"), **installed)
                return 0
            return serve(prefix, args.port, api_only=args.api_only, installed=installed,
                         open_workbench=args.open_browser, **clients)
    except KeyboardInterrupt:
        emit(status="stopped")
        return 130
    except (BootstrapError, OSError, ValueError, subprocess.SubprocessError) as exc:
        emit(status="error", error=str(exc), next="检查 stderr 与 --help；保留已有数据，不自动重试或接管服务")
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
