"""显式选择的本机 Bearer 文件；不把凭证放入命令行、URL 或日志。"""
from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path


def read_token(path: Path) -> str:
    """只读取已有私有文件；打开浏览器不能另造一份与服务不符的 token。"""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077):
            raise ValueError("token 文件须为当前用户所有、权限 0600 的普通文件；不会自动改权限")
        raw = stream.read(513)
    try:
        token = raw.decode("ascii").strip()
    except UnicodeError as exc:
        raise ValueError("token 文件须包含 ASCII 随机 token") from exc
    if len(raw) > 512 or not 32 <= len(token) <= 256 or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for c in token):
        raise ValueError("token 文件须包含 32–256 字符的 URL-safe 随机 token")
    return token


def load_or_create_token(path: Path) -> str:
    """只创建新文件或读取当前用户的私有普通文件，不修复或覆盖未知目标。"""
    flags = os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | flags, 0o600)
    except FileExistsError:
        return read_token(path)
    else:
        token = secrets.token_urlsafe(32)
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            stream.write(token + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        return token
