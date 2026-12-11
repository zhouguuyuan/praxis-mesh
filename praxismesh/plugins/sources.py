"""固定 GitHub commit 获取与有界数据解包；绝不运行下载内容或安装脚本。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import gzip
import io
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tarfile
import urllib.error
import urllib.parse
import urllib.request

from .manifest import PluginError

OWNER_MARKER = "_praxismesh-install.json"


@dataclass(frozen=True)
class PackageLimits:
    max_files: int = 512
    max_file_bytes: int = 2 * 1024 * 1024
    max_total_bytes: int = 16 * 1024 * 1024
    max_download_bytes: int = 8 * 1024 * 1024
    max_tar_bytes: int = 20 * 1024 * 1024
    max_depth: int = 24
    max_archive_entries: int = 4096

    def __post_init__(self):
        if any(type(value) is not int or value <= 0 for value in asdict(self).values()):
            raise PluginError("invalid_limits", "安装预算必须为正整数")


def github_source(repository: str, revision: str) -> str:
    if (not isinstance(repository, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}", repository)
            or repository.split("/")[-1] in {".", ".."}):
        raise PluginError("invalid_source", "GitHub 来源必须是明确的 owner/repository，不接受任意 URL")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", revision):
        raise PluginError("unpinned_source", "GitHub 安装必须指定完整 40 位 commit；分支和可移动 tag 不足以固定版本")
    return f"https://codeload.github.com/{repository}/tar.gz/{revision.lower()}"


def package_subdirectory(value: str | None) -> str | None:
    """来源内的可选包路径；不是 URL 片段，不解码或规范化模糊输入。"""
    if value is None:
        return None
    if (not isinstance(value, str) or not value or len(value) > 512
            or any(char in value for char in "\\:%?#")
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise PluginError("invalid_subdirectory", "subdirectory 必须是规范的非空相对 POSIX 目录")
    parts = value.split("/")
    if (len(parts) > 24 or any(part in {"", ".", ".."} or len(part) > 255 for part in parts)
            or PurePosixPath(value).is_absolute()):
        raise PluginError("invalid_subdirectory", "subdirectory 不能绝对寻址、包含空分量或 .／..")
    return value


def select_package(root: Path, subdirectory: str | None) -> Path:
    """仅在本次私有安全解包根内选择包，逐级拒绝符号链接。"""
    relative = package_subdirectory(subdirectory)
    if relative is None:
        return root
    descriptor = None
    try:
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for part in relative.split("/"):
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
    except OSError as exc:
        raise PluginError("subdirectory_missing_or_unsafe", "所选插件子目录不存在、不是目录或包含链接") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    return root.joinpath(*relative.split("/"))


class _PinnedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != "https" or target.netloc != "codeload.github.com":
            raise PluginError("unsafe_redirect", "下载重定向离开固定 GitHub 主机；已停止")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_github(url: str, max_bytes: int, *, proxy: str | None = "http://127.0.0.1:7890") -> bytes:
    """只用于 github_source 的输出；远程执行宿主可由其配置显式指定 proxy=None。"""
    target = urllib.parse.urlsplit(url)
    if target.scheme != "https" or target.netloc != "codeload.github.com" or target.username or target.password:
        raise PluginError("invalid_source", "只允许固定 GitHub HTTPS 归档主机")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": proxy} if proxy else {}), _PinnedRedirect())
    request = urllib.request.Request(url, headers={"User-Agent": "praxismesh-plugin-client", "Accept": "application/gzip"})
    try:
        with opener.open(request, timeout=30) as response:
            data = response.read(max_bytes + 1)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise PluginError("download_failed", f"GitHub 下载失败（{type(exc).__name__}）；没有自动重试") from exc
    if len(data) > max_bytes:
        raise PluginError("download_limit", "GitHub 归档超过下载预算")
    return data


def _member_path(value: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or any(ord(char) < 32 for char in value):
        raise PluginError("unsafe_archive", "归档路径包含非法字符")
    path = PurePosixPath(value)
    if (path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] in {".", ".."}
            or value.rstrip("/") != path.as_posix()):
        raise PluginError("unsafe_archive", "归档路径不能绝对寻址、重叠规范化或逃逸")
    if any(len(part) > 255 for part in path.parts):
        raise PluginError("unsafe_archive", "归档路径分量过长")
    return path


def extract_github(data: bytes, destination: Path, limits: PackageLimits, *, subdirectory=None) -> Path:
    """全量校验归档，仅落盘显式目标；根安装保留原预算语义。"""
    selected = package_subdirectory(subdirectory)
    selected_parts = tuple(selected.split("/")) if selected is not None else None
    if not isinstance(data, bytes) or len(data) > limits.max_download_bytes:
        raise PluginError("download_limit", "归档不是有界 bytes")
    if not destination.is_dir() or destination.is_symlink() or any(destination.iterdir()):
        raise PluginError("unsafe_staging", "每个下载必须使用独立的新空目录")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            tar_data = stream.read(limits.max_tar_bytes + 1)
        if len(tar_data) > limits.max_tar_bytes:
            raise PluginError("archive_limit", "gzip 展开超过归档预算")
        roots, seen, total, count, selected_count = set(), set(), 0, 0, 0
        file_paths, directory_paths = set(), set()
        with tarfile.open(fileobj=io.BytesIO(tar_data), mode="r:") as archive:
            for member in archive:
                count += 1
                header_limit = limits.max_files if selected_parts is None else limits.max_archive_entries
                if count > header_limit:
                    raise PluginError("archive_limit", "归档成员头超过预算")
                path = _member_path(member.name)
                if len(path.parts) > limits.max_depth:
                    raise PluginError("archive_limit", "归档目录深度超过预算")
                roots.add(path.parts[0])
                if len(roots) != 1 or path.as_posix() in seen:
                    raise PluginError("unsafe_archive", "GitHub 归档必须仅含一个根目录，且不能重复路径")
                seen.add(path.as_posix())
                if (not member.isdir() and not member.isfile()) or member.issparse():
                    raise PluginError("unsafe_archive", "归档只接受普通目录/文件；拒绝链接、设备、FIFO和稀疏成员")
                if member.size < 0 or member.offset_data + member.size > len(tar_data):
                    raise PluginError("unsafe_archive", "归档声明的数据长度越界")
                parents = {parent.as_posix() for parent in path.parents if parent.as_posix() != "."}
                if parents & file_paths or member.isfile() and path.as_posix() in directory_paths:
                    raise PluginError("unsafe_archive", "归档文件与目录拓扑冲突")
                directory_paths.update(parents)
                if member.isdir():
                    directory_paths.add(path.as_posix())
                else:
                    if len(path.parts) == 1:
                        raise PluginError("unsafe_archive", "GitHub 归档根必须是目录")
                    file_paths.add(path.as_posix())
                relative_parts = path.parts[1:]
                if selected_parts is not None and relative_parts[:len(selected_parts)] != selected_parts:
                    continue
                selected_count += 1
                if selected_count > limits.max_files:
                    raise PluginError("archive_limit", "所选插件包成员超过预算")
                if member.size > limits.max_file_bytes:
                    raise PluginError("archive_limit", "归档单文件超过预算")
                total += member.size
                if total > limits.max_total_bytes:
                    raise PluginError("archive_limit", "归档总文件体积超过预算")
                target = destination.joinpath(*path.parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True, mode=0o700)
                else:
                    if len(path.parts) == 1:
                        raise PluginError("unsafe_archive", "GitHub 归档根必须是目录")
                    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    source = archive.extractfile(member)
                    if source is None:
                        raise PluginError("unsafe_archive", "无法读取归档文件")
                    with source, target.open("xb") as sink:
                        raw = source.read(member.size + 1)
                        if len(raw) != member.size:
                            raise PluginError("unsafe_archive", "归档文件长度不一致")
                        sink.write(raw)
                    target.chmod(0o600)
        if len(roots) != 1:
            raise PluginError("unsafe_archive", "归档没有可安装目录")
        return destination / next(iter(roots))
    except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
        if isinstance(exc, PluginError):
            raise
        raise PluginError("unsafe_archive", f"归档格式无效（{type(exc).__name__}）") from exc


def copy_package(source: Path, destination: Path, limits: PackageLimits, *, skip_owner_marker=False) -> None:
    """fd锚定复制，不执行代码；执行快照可跳过根目录的宿主安装标记。

    安装调用保持默认拒绝所有权文件；该开关不解析或信任标记内容。
    """
    source = source.expanduser().resolve(strict=True)
    if not source.is_dir() or destination.exists() or destination.is_symlink():
        raise PluginError("unsafe_source", "源须为目录，快照目标必须尚不存在")
    destination.mkdir(mode=0o700)
    count, total = 0, 0

    def walk(fd: int, target: Path, depth: int):
        nonlocal count, total
        if depth > limits.max_depth:
            raise PluginError("package_limit", "包目录深度超过预算")
        with os.scandir(fd) as iterator:
            names = []
            for entry in iterator:
                count += 1
                if count > limits.max_files:
                    raise PluginError("package_limit", "包成员超过预算")
                names.append(entry.name)
        for name in sorted(names):
            if name.startswith(".") or name in {"__pycache__", "node_modules", "venv"}:
                continue
            if name == OWNER_MARKER:
                if skip_owner_marker and depth == 0:
                    continue
                raise PluginError("unsafe_source", "包包含宿主保留的安装所有权文件")
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                raise PluginError("unsafe_source", "插件包不接受符号链接")
            if stat.S_ISDIR(info.st_mode):
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    output = target / name
                    output.mkdir(mode=0o700)
                    walk(child, output, depth + 1)
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode):
                if info.st_size > limits.max_file_bytes or total + info.st_size > limits.max_total_bytes:
                    raise PluginError("package_limit", "包文件超出单文件或总体积预算")
                child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                try:
                    opened = os.fstat(child)
                    if (not stat.S_ISREG(opened.st_mode)
                            or (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)
                            != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)):
                        raise PluginError("source_changed", "文件在安装读取前发生变化")
                    remaining = min(limits.max_file_bytes, limits.max_total_bytes - total)
                    chunks, size = [], 0
                    while size < remaining:
                        data = os.read(child, min(65536, remaining - size))
                        if not data:
                            break
                        chunks.append(data)
                        size += len(data)
                    after = os.fstat(child)
                    if (opened.st_size != size or (opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
                        raise PluginError("source_changed", "文件在安装读取时变化或超出预算")
                    total += size
                    with (target / name).open("xb") as sink:
                        for chunk in chunks:
                            sink.write(chunk)
                    (target / name).chmod(0o600)
                finally:
                    os.close(child)
            else:
                raise PluginError("unsafe_source", "插件包仅接受普通文件和目录")
    root_fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        walk(root_fd, destination, 0)
    finally:
        os.close(root_fd)
