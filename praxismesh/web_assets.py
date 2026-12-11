"""显式准备并服务可信构建的工作台；Core 不下载依赖或启动 Node。"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile

_MARKER = "agentos-generated-web-bundle/1\n"
_HINT = ("当前安装不含已构建工作台。请使用包含工作台的发行 wheel；源码构建先执行 "
         "npm --prefix apps/web ci、npm --prefix apps/web run build，再运行 "
         "python3 -I tools/prepare_web.py --dist apps/web/dist --package-root praxismesh。")


def _public_path(path: str) -> bool:
    if path in {"/", "/index.html"}:
        return True
    parts = path.split("/")
    return (path.startswith("/assets/") and all(part and not part.startswith(".") and "\\" not in part
                                                 for part in parts[1:]))


def install_workbench(app, *, directory: str | Path | None = None) -> dict:
    """在 API 路由之后挂载固定资源；Host／Origin／API 认证仍由服务中间件负责。"""
    from starlette.exceptions import HTTPException
    from starlette.responses import JSONResponse
    from starlette.staticfiles import StaticFiles

    root = Path(directory) if directory is not None else Path(__file__).with_name("_web")
    available = (not root.is_symlink() and root.is_dir() and (root / "index.html").is_file()
                 and not (root / "index.html").is_symlink() and (root / "assets").is_dir()
                 and not (root / "assets").is_symlink())
    if not available:
        async def unavailable():
            return JSONResponse({"detail": _HINT, "code": "workbench_not_bundled"}, status_code=503)
        app.add_api_route("/", unavailable, methods=["GET", "HEAD"], include_in_schema=False)
        return {"enabled": False, "reason": _HINT}

    class PublicBundle(StaticFiles):
        async def __call__(self, scope, receive, send):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            await super().__call__(scope, receive, send)

        async def get_response(self, path, scope):
            public = "/" if path == "." else "/" + path.lstrip("/")
            if scope["method"] not in {"GET", "HEAD"} or not _public_path(public):
                raise HTTPException(404)
            return await super().get_response(path, scope)

    app.mount("/", PublicBundle(directory=root, html=True, follow_symlink=False), name="workbench")
    return {"enabled": True, "reason": "随安装包提供的静态工作台；API 与终端仍需原本的本地认证"}


def _read_file(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f"构建输入须为有界普通文件且不能是符号链接：{path}")
    return path.read_bytes()


def _runtime_licenses(project: Path) -> bytes:
    lock = json.loads(_read_file(project / "package-lock.json", 4 * 1024 * 1024))
    packages = lock.get("packages")
    if not isinstance(packages, dict) or len(packages) > 4096:
        raise ValueError("Web 构建需要含 packages 的有界 package-lock.json")
    chunks = ["第三方依赖及构建器运行时辅助代码许可证；保留各自授权，不由平台 MIT 许可证重新授权。\n"]
    runtime_helpers = {"node_modules/vite", "node_modules/esbuild", "node_modules/rollup", "node_modules/rolldown"}
    for relative, metadata in sorted(packages.items()):
        if not relative or (metadata.get("dev") is True and relative not in runtime_helpers):
            continue
        parts = relative.split("/")
        if not relative.startswith("node_modules/") or any(part in {"", ".", ".."} for part in parts):
            raise ValueError("package-lock 包路径不合法")
        package = project / relative
        if not package.resolve().is_relative_to(project.resolve()):
            raise ValueError("许可证路径不能离开显式 Web 工程")
        candidates = sorted({path for pattern in ("LICENSE*", "LICENCE*", "license*", "licence*", "NOTICE*", "notice*")
                             for path in package.glob(pattern) if path.is_file()})
        if not candidates and relative == "node_modules/react-compiler-runtime" and metadata.get("version") == "1.0.0":
            # 该发布包遗漏 LICENSE，源码头指向 React 根许可；来源及精确提交见 licenses/README.md。
            reference = project / "licenses" / "react-compiler-runtime-1.0.0.LICENSE"
            if reference.is_file():
                candidates = [reference]
        if not candidates:
            raise ValueError(f"缺少 {relative} 的许可证文本；先 npm ci，不能仅凭 license 标签发布")
        chunks.append(f"\n--- {relative} @ {metadata.get('version', 'unknown')} ---\n")
        for path in candidates:
            chunks.append(_read_file(path, 256 * 1024).decode("utf-8"))
    payload = "\n".join(chunks).encode("utf-8")
    if len(payload) > 8 * 1024 * 1024:
        raise ValueError("第三方许可证文本超过 8 MiB；未修改目标")
    return payload


def prepare_web_bundle(source_dist: str | Path, package_root: str | Path) -> dict:
    """从显式可信 Vite dist 生成包资源；不执行输入目录中的代码，不触碰未标记目标。"""
    source, package = Path(source_dist), Path(package_root)
    if source.is_symlink() or not source.is_dir() or not (package / "__init__.py").is_file() or package.is_symlink():
        raise ValueError("须显式指定真实 Web dist 与含 __init__.py 的目标 praxismesh 包目录")
    if not (source / "index.html").is_file() or not (source / "assets").is_dir():
        raise ValueError("dist 缺少 index.html／assets；请先执行 npm run build")
    selected = []
    size = 0
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            raise ValueError("Web 构建产物不能包含符号链接")
        if path.is_dir():
            continue
        relative = path.relative_to(source)
        if relative.as_posix() == "assets/third-party-licenses.txt" or not _public_path("/" + relative.as_posix()):
            raise ValueError(f"dist 含非公开资源或占用生成资源名：{relative}")
        body = _read_file(path, 16 * 1024 * 1024)
        size += len(body)
        selected.append((relative, body))
        if len(selected) > 512 or size > 16 * 1024 * 1024:
            raise ValueError("Web 构建产物超过 512 文件／16 MiB；未修改目标")
    licenses = _runtime_licenses(source.parent)
    destination = package / "_web"
    if destination.exists() or destination.is_symlink():
        marker = destination / ".praxismesh-web-bundle"
        if destination.is_symlink() or not marker.is_file() or _read_file(marker, 100) != _MARKER.encode():
            raise ValueError("目标 _web 不是本工具生成的目录；保留原内容，改用独立构建候选目录")
    staging = Path(tempfile.mkdtemp(prefix=".web-bundle-", dir=package))
    try:
        for relative, body in selected:
            target = staging / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
        (staging / "assets").mkdir(exist_ok=True)
        (staging / "assets" / "third-party-licenses.txt").write_bytes(licenses)
        (staging / ".praxismesh-web-bundle").write_text(_MARKER, encoding="utf-8")
        if destination.exists():
            shutil.rmtree(destination)
        staging.rename(destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return {"directory": str(destination), "public_files": len(selected) + 1,
            "bytes": size + len(licenses), "model_calls": 0, "node_started": False}
