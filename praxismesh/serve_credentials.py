"""Explicit local Bearer file; never put credentials in argv, URLs or logs."""
from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path


def read_token(path: Path) -> str:
    """Read an existing private file; opening the browser must not invent a token different from the service’s."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077):
            raise ValueError("token file must be a current-user regular file with mode 0600; permissions are not changed automatically")
        raw = stream.read(513)
    try:
        token = raw.decode("ascii").strip()
    except UnicodeError as exc:
        raise ValueError("token file must contain an ASCII random token") from exc
    if len(raw) > 512 or not 32 <= len(token) <= 256 or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for c in token):
        raise ValueError("token file must contain a 32–256-character URL-safe random token")
    return token


def load_or_create_token(path: Path) -> str:
    """Create a new file or read a current-user private regular file, never repair/overwrite unknown targets."""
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
