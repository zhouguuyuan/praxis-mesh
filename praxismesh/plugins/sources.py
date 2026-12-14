"""Fetch pinned GitHub commits and extract bounded data without executing downloads or installation scripts."""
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
            raise PluginError("invalid_limits", "Installation budgets must be positive integers")


def github_source(repository: str, revision: str) -> str:
    if (not isinstance(repository, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}", repository)
            or repository.split("/")[-1] in {".", ".."}):
        raise PluginError("invalid_source", "GitHub source must be explicit owner/repository, not an arbitrary URL")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", revision):
        raise PluginError("unpinned_source", "GitHub installation requires a full 40-character commit; branches and movable tags do not pin versions")
    return f"https://codeload.github.com/{repository}/tar.gz/{revision.lower()}"


def package_subdirectory(value: str | None) -> str | None:
    """Optional package path within a source; not a URL fragment. Never decode/normalize ambiguous input."""
    if value is None:
        return None
    if (not isinstance(value, str) or not value or len(value) > 512
            or any(char in value for char in "\\:%?#")
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise PluginError("invalid_subdirectory", "subdirectory must be a canonical nonempty relative POSIX directory")
    parts = value.split("/")
    if (len(parts) > 24 or any(part in {"", ".", ".."} or len(part) > 255 for part in parts)
            or PurePosixPath(value).is_absolute()):
        raise PluginError("invalid_subdirectory", "subdirectory cannot be absolute or contain empty, . or .. components")
    return value


def select_package(root: Path, subdirectory: str | None) -> Path:
    """Select packages only within this private safe extraction root, rejecting links at every level."""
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
        raise PluginError("subdirectory_missing_or_unsafe", "Selected plugin subdirectory is missing, not a directory or contains links") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    return root.joinpath(*relative.split("/"))


class _PinnedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != "https" or target.netloc != "codeload.github.com":
            raise PluginError("unsafe_redirect", "Download redirected outside the pinned GitHub host; stopped")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_github(url: str, max_bytes: int, *, proxy: str | None = "http://127.0.0.1:7890") -> bytes:
    """Accept github_source output only; remote hosts may explicitly configure proxy=None."""
    target = urllib.parse.urlsplit(url)
    if target.scheme != "https" or target.netloc != "codeload.github.com" or target.username or target.password:
        raise PluginError("invalid_source", "Only pinned GitHub HTTPS archive hosts are allowed")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": proxy} if proxy else {}), _PinnedRedirect())
    request = urllib.request.Request(url, headers={"User-Agent": "praxismesh-plugin-client", "Accept": "application/gzip"})
    try:
        with opener.open(request, timeout=30) as response:
            data = response.read(max_bytes + 1)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise PluginError("download_failed", f"GitHub download failed ({type(exc).__name__}); no automatic retry") from exc
    if len(data) > max_bytes:
        raise PluginError("download_limit", "GitHub archive exceeds download budget")
    return data


def _member_path(value: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or any(ord(char) < 32 for char in value):
        raise PluginError("unsafe_archive", "Archive path contains invalid characters")
    path = PurePosixPath(value)
    if (path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] in {".", ".."}
            or value.rstrip("/") != path.as_posix()):
        raise PluginError("unsafe_archive", "Archive paths cannot be absolute, ambiguously normalized or escape the root")
    if any(len(part) > 255 for part in path.parts):
        raise PluginError("unsafe_archive", "Archive path component is too long")
    return path


def extract_github(data: bytes, destination: Path, limits: PackageLimits, *, subdirectory=None) -> Path:
    """Validate the complete archive; write only the explicit target, preserving root-installation budget semantics."""
    selected = package_subdirectory(subdirectory)
    selected_parts = tuple(selected.split("/")) if selected is not None else None
    if not isinstance(data, bytes) or len(data) > limits.max_download_bytes:
        raise PluginError("download_limit", "Archive must be bounded bytes")
    if not destination.is_dir() or destination.is_symlink() or any(destination.iterdir()):
        raise PluginError("unsafe_staging", "Each download requires a separate new empty directory")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            tar_data = stream.read(limits.max_tar_bytes + 1)
        if len(tar_data) > limits.max_tar_bytes:
            raise PluginError("archive_limit", "gzip expansion exceeds archive budget")
        roots, seen, total, count, selected_count = set(), set(), 0, 0, 0
        file_paths, directory_paths = set(), set()
        with tarfile.open(fileobj=io.BytesIO(tar_data), mode="r:") as archive:
            for member in archive:
                count += 1
                header_limit = limits.max_files if selected_parts is None else limits.max_archive_entries
                if count > header_limit:
                    raise PluginError("archive_limit", "Archive member headers exceed budget")
                path = _member_path(member.name)
                if len(path.parts) > limits.max_depth:
                    raise PluginError("archive_limit", "Archive directory depth exceeds budget")
                roots.add(path.parts[0])
                if len(roots) != 1 or path.as_posix() in seen:
                    raise PluginError("unsafe_archive", "GitHub archive must have exactly one root directory and no duplicate paths")
                seen.add(path.as_posix())
                if (not member.isdir() and not member.isfile()) or member.issparse():
                    raise PluginError("unsafe_archive", "Archive accepts regular files/directories only; links, devices, FIFOs and sparse members are rejected")
                if member.size < 0 or member.offset_data + member.size > len(tar_data):
                    raise PluginError("unsafe_archive", "Declared archive data length is out of bounds")
                parents = {parent.as_posix() for parent in path.parents if parent.as_posix() != "."}
                if parents & file_paths or member.isfile() and path.as_posix() in directory_paths:
                    raise PluginError("unsafe_archive", "Archive file/directory topology conflicts")
                directory_paths.update(parents)
                if member.isdir():
                    directory_paths.add(path.as_posix())
                else:
                    if len(path.parts) == 1:
                        raise PluginError("unsafe_archive", "GitHub archive root must be a directory")
                    file_paths.add(path.as_posix())
                relative_parts = path.parts[1:]
                if selected_parts is not None and relative_parts[:len(selected_parts)] != selected_parts:
                    continue
                selected_count += 1
                if selected_count > limits.max_files:
                    raise PluginError("archive_limit", "Selected plugin package exceeds member budget")
                if member.size > limits.max_file_bytes:
                    raise PluginError("archive_limit", "Archive file exceeds single-file budget")
                total += member.size
                if total > limits.max_total_bytes:
                    raise PluginError("archive_limit", "Archive exceeds total file-size budget")
                target = destination.joinpath(*path.parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True, mode=0o700)
                else:
                    if len(path.parts) == 1:
                        raise PluginError("unsafe_archive", "GitHub archive root must be a directory")
                    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    source = archive.extractfile(member)
                    if source is None:
                        raise PluginError("unsafe_archive", "Cannot read archive file")
                    with source, target.open("xb") as sink:
                        raw = source.read(member.size + 1)
                        if len(raw) != member.size:
                            raise PluginError("unsafe_archive", "Archive file length mismatched")
                        sink.write(raw)
                    target.chmod(0o600)
        if len(roots) != 1:
            raise PluginError("unsafe_archive", "Archive has no installable directory")
        return destination / next(iter(roots))
    except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
        if isinstance(exc, PluginError):
            raise
        raise PluginError("unsafe_archive", f"Invalid archive format ({type(exc).__name__})") from exc


def copy_package(source: Path, destination: Path, limits: PackageLimits, *, skip_owner_marker=False) -> None:
    """File-descriptor-anchored copy without execution; execution snapshots may omit the root host installation marker.

    Installation rejects ownership files by default; this option neither parses nor trusts marker contents.
    """
    source = source.expanduser().resolve(strict=True)
    if not source.is_dir() or destination.exists() or destination.is_symlink():
        raise PluginError("unsafe_source", "Source must be a directory and snapshot target must not exist")
    destination.mkdir(mode=0o700)
    count, total = 0, 0

    def walk(fd: int, target: Path, depth: int):
        nonlocal count, total
        if depth > limits.max_depth:
            raise PluginError("package_limit", "Package directory depth exceeds budget")
        with os.scandir(fd) as iterator:
            names = []
            for entry in iterator:
                count += 1
                if count > limits.max_files:
                    raise PluginError("package_limit", "Package member count exceeds budget")
                names.append(entry.name)
        for name in sorted(names):
            if name.startswith(".") or name in {"__pycache__", "node_modules", "venv"}:
                continue
            if name == OWNER_MARKER:
                if skip_owner_marker and depth == 0:
                    continue
                raise PluginError("unsafe_source", "Package contains a host-reserved installation ownership file")
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                raise PluginError("unsafe_source", "Plugin packages do not accept symbolic links")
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
                    raise PluginError("package_limit", "Package exceeds single-file or total size budget")
                child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                try:
                    opened = os.fstat(child)
                    if (not stat.S_ISREG(opened.st_mode)
                            or (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)
                            != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)):
                        raise PluginError("source_changed", "File changed before installation read")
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
                        raise PluginError("source_changed", "File changed during installation read or exceeded budget")
                    total += size
                    with (target / name).open("xb") as sink:
                        for chunk in chunks:
                            sink.write(chunk)
                    (target / name).chmod(0o600)
                finally:
                    os.close(child)
            else:
                raise PluginError("unsafe_source", "Plugin packages accept regular files and directories only")
    root_fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        walk(root_fd, destination, 0)
    finally:
        os.close(root_fd)
