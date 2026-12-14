"""Explicitly prepare/serve a trusted workbench build; Core neither downloads dependencies nor starts Node."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile

_MARKER = "agentos-generated-web-bundle/1\n"
_HINT = ("This installation lacks a built workbench. Use a wheel containing it; source builds must first run "
         "npm --prefix apps/web ci and npm --prefix apps/web run build, then run "
         "python3 -I tools/prepare_web.py --dist apps/web/dist --package-root praxismesh.")


def _public_path(path: str) -> bool:
    if path in {"/", "/index.html"}:
        return True
    parts = path.split("/")
    return (path.startswith("/assets/") and all(part and not part.startswith(".") and "\\" not in part
                                                 for part in parts[1:]))


def install_workbench(app, *, directory: str | Path | None = None) -> dict:
    """Mount fixed assets after API routes; service middleware retains Host/Origin/API authentication."""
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
    return {"enabled": True, "reason": "Static workbench bundled with installation; API/terminal still require existing local authentication"}


def _read_file(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f"Build inputs must be bounded regular files, never symbolic links: {path}")
    return path.read_bytes()


def _runtime_licenses(project: Path) -> bytes:
    lock = json.loads(_read_file(project / "package-lock.json", 4 * 1024 * 1024))
    packages = lock.get("packages")
    if not isinstance(packages, dict) or len(packages) > 4096:
        raise ValueError("Web build requires bounded package-lock.json containing packages")
    chunks = ["Third-party dependency and build-runtime licenses retain their own grants; the platform MIT license does not relicense them.\n"]
    runtime_helpers = {"node_modules/vite", "node_modules/esbuild", "node_modules/rollup", "node_modules/rolldown"}
    for relative, metadata in sorted(packages.items()):
        if not relative or (metadata.get("dev") is True and relative not in runtime_helpers):
            continue
        parts = relative.split("/")
        if not relative.startswith("node_modules/") or any(part in {"", ".", ".."} for part in parts):
            raise ValueError("Invalid package-lock package path")
        package = project / relative
        if not package.resolve().is_relative_to(project.resolve()):
            raise ValueError("License paths must remain within the explicit Web project")
        candidates = sorted({path for pattern in ("LICENSE*", "LICENCE*", "license*", "licence*", "NOTICE*", "notice*")
                             for path in package.glob(pattern) if path.is_file()})
        if not candidates and relative == "node_modules/react-compiler-runtime" and metadata.get("version") == "1.0.0":
            # This package omits LICENSE; source headers point to the React root license. See licenses/README.md for provenance/exact commit.
            reference = project / "licenses" / "react-compiler-runtime-1.0.0.LICENSE"
            if reference.is_file():
                candidates = [reference]
        if not candidates:
            raise ValueError(f"Missing {relative} license text; run npm ci first, never publish based on license labels alone")
        chunks.append(f"\n--- {relative} @ {metadata.get('version', 'unknown')} ---\n")
        for path in candidates:
            chunks.append(_read_file(path, 256 * 1024).decode("utf-8"))
    payload = "\n".join(chunks).encode("utf-8")
    if len(payload) > 8 * 1024 * 1024:
        raise ValueError("Third-party license text exceeds 8 MiB; target unchanged")
    return payload


def prepare_web_bundle(source_dist: str | Path, package_root: str | Path) -> dict:
    """Generate packaged assets from explicit trusted Vite dist without executing input-directory code or touching unmarked targets."""
    source, package = Path(source_dist), Path(package_root)
    if source.is_symlink() or not source.is_dir() or not (package / "__init__.py").is_file() or package.is_symlink():
        raise ValueError("Explicit actual Web dist and a target praxismesh package containing __init__.py are required")
    if not (source / "index.html").is_file() or not (source / "assets").is_dir():
        raise ValueError("dist lacks index.html/assets; run npm run build first")
    selected = []
    size = 0
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            raise ValueError("Web build output must not contain symbolic links")
        if path.is_dir():
            continue
        relative = path.relative_to(source)
        if relative.as_posix() == "assets/third-party-licenses.txt" or not _public_path("/" + relative.as_posix()):
            raise ValueError(f"dist contains nonpublic resources or reserved generated names: {relative}")
        body = _read_file(path, 16 * 1024 * 1024)
        size += len(body)
        selected.append((relative, body))
        if len(selected) > 512 or size > 16 * 1024 * 1024:
            raise ValueError("Web build exceeds 512 files/16 MiB; target unchanged")
    licenses = _runtime_licenses(source.parent)
    destination = package / "_web"
    if destination.exists() or destination.is_symlink():
        marker = destination / ".praxismesh-web-bundle"
        if destination.is_symlink() or not marker.is_file() or _read_file(marker, 100) != _MARKER.encode():
            raise ValueError("Target _web was not generated by this tool; retain it and use an independent build candidate directory")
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
