"""离线租约原型专用的控制器目录存储；不修改通用 transactions/persistence。

信任前提：目录由单一控制器独占管理，身份收据通过调用方可信通道传入。
没有身份收据就拒绝重开，不能从任意路径、JSON、环境变量自动认领身份。
目录 fd 固定根目录；固定锁 inode 串行化参与方；每次提交使用相对 dir_fd 的
NOFOLLOW/O_EXCL 常规文件操作，状态 rename 前后检查链接数与目录项身份。

边界：Python 类型、UID、0700 都不是认证。任意同 UID/root 写者可在最后检查后
替换目录项，本实现不能证明对这种写者竞态安全，因此仍阻断生产/不可信共享目录
接入，不声称安全沙箱。目录祖先移动、挂载别名、整目录复制/回滚也不靠 realpath
检查解决；调用方须保护并持久保存身份收据与目录。检测到身份漂移写入持久阻断标志，
不自动修复。锁缺失不重建。replacement 一经尝试，即使调用本身抛错也不能据此
判断未提交。仅在锁内核验原状态 inode/内容未变、暂存目录项仍绑定原 fd 且内容完整、
锁身份未变时，才保留可确认的 pre-commit 异常；初始化的 replacement 失败不做此降级。
其他情况一律阻断并报告提交结果不确定，不得以新的 store/请求 ID 自动重试。
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import errno
import fcntl
import json
import os
from pathlib import Path
import secrets
import stat


STATE = "state.json"
LOCK = "lock"
BLOCKED = "blocked"


class StoreIOError(RuntimeError):
    def __init__(self, code, detail):
        self.code = code
        super().__init__(f"{code}: {detail}")


class StoreCommitUncertain(StoreIOError):
    """replacement 已尝试且不能确认未提交；不得当成无写入拒绝或自动重试。"""


@dataclass(frozen=True)
class StoreIdentity:
    """调用方须持久保存的控制器收据，不是签名或身份认证。"""

    store_id: str
    directory_device: int
    directory_inode: int
    lock_device: int
    lock_inode: int


def _fail(code, detail):
    raise StoreIOError(code, detail)


def _required_flags():
    if not all(hasattr(os, flag) for flag in ("O_NOFOLLOW", "O_DIRECTORY", "O_CLOEXEC")):
        _fail("IO_UNSUPPORTED", "缺少 NOFOLLOW/目录 fd 支持，不允许退化为路径检查")
    return os.O_NOFOLLOW | os.O_CLOEXEC


def _inode(info):
    return info.st_dev, info.st_ino


def _directory_path(path):
    if not isinstance(path, (str, Path)) or not Path(path).is_absolute():
        _fail("STORE_PATH", "必须显式提供绝对路径")
    parts = str(path).split("/")[1:]
    if not parts or any(part in ("", ".", "..") for part in parts):
        _fail("STORE_PATH", "目录路径不能含空段、点段或父目录段")
    return parts


def _open_parent(path):
    parts = _directory_path(path)
    flags = _required_flags() | os.O_RDONLY | os.O_DIRECTORY
    fd = os.open("/", flags)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd, parts[-1]
    except BaseException:
        os.close(fd)
        raise


def _private_directory(fd):
    info = os.fstat(fd)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        _fail("STORE_OWNER", "store 目录须由当前控制器 UID 持有且模式严格为 0700")
    return info


def _regular(fd):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600):
        _fail("STORE_FILE", "仅接受控制器持有的 0600 单链接常规文件")
    return info


def _open_file(directory_fd, name, flags):
    fd = os.open(name, flags | _required_flags() | os.O_NONBLOCK, 0o600, dir_fd=directory_fd)
    try:
        _regular(fd)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _entry_matches(directory_fd, name, fd):
    info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    opened = _regular(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or _inode(info) != _inode(opened)):
        _fail("STORE_REPLACED", f"目录项 {name} 与打开的常规文件不一致")


def _contents(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    with os.fdopen(os.dup(fd), "rb") as handle:
        return handle.read()


def _read(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    with os.fdopen(os.dup(fd), "r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        _fail("STORE_FORMAT", "状态必须是对象")
    return value


class DirectoryStore:
    def __init__(self, path, identity=None):
        _directory_path(path)
        if identity is not None and type(identity) is not StoreIdentity:
            _fail("STORE_IDENTITY", "身份收据必须由控制器显式提供")
        self.path = str(path)
        self.identity = identity
        self._blocked = False

    def _poison(self, directory_fd):
        # 不覆盖已有标志，不按路径跟随链接；检测异常后只保留阻断，不修复数据。
        if self.identity is not None and _inode(os.fstat(directory_fd)) != (
                self.identity.directory_device, self.identity.directory_inode):
            return  # 不得因路径替换而阻断另一个不属于本控制器的目录。
        self._blocked = True
        try:
            fd = _open_file(directory_fd, BLOCKED, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            try:
                os.write(fd, b"identity drift; manual offline review required\n")
                os.fsync(fd)
            finally:
                os.close(fd)
            os.fsync(directory_fd)
        except (OSError, StoreIOError):
            pass  # 无法留下标志也不得继续操作；本次异常仍向外传播。

    def create(self, state):
        if self.identity is not None:
            _fail("STORE_EXISTS", "已绑定的 store 不允许重新初始化")
        parent, name = _open_parent(self.path)
        directory_fd = lock_fd = None
        try:
            os.mkdir(name, mode=0o700, dir_fd=parent)  # 必须是全新目录，不接管既有文件/目录。
            directory_fd = os.open(name, _required_flags() | os.O_RDONLY | os.O_DIRECTORY, dir_fd=parent)
            directory_info = _private_directory(directory_fd)
            if _inode(os.stat(name, dir_fd=parent, follow_symlinks=False)) != _inode(directory_info):
                _fail("STORE_REPLACED", "创建的目录已被替换")
            lock_fd = _open_file(directory_fd, LOCK, os.O_RDWR | os.O_CREAT | os.O_EXCL)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            store_id = secrets.token_hex(32)
            lock_bytes = json.dumps({"store_id": store_id}).encode("utf-8")
            os.write(lock_fd, lock_bytes)
            os.fsync(lock_fd)
            lock_info = _regular(lock_fd)
            identity = StoreIdentity(store_id, *_inode(directory_info), *_inode(lock_info))
            state["store_id"] = store_id
            self._commit(directory_fd, lock_fd, state, old_fd=None, identity=identity)
            try:
                os.fsync(parent)
            except OSError as exc:
                self._poison(directory_fd)
                raise StoreCommitUncertain("COMMIT_UNCERTAIN", "初始化状态已替换但父目录同步失败") from exc
            self.identity = identity
            return state
        except FileExistsError as exc:
            raise StoreIOError("STORE_EXISTS", "store 路径已存在；不覆盖、不迁移、不重建") from exc
        finally:
            if lock_fd is not None:
                os.close(lock_fd)
            if directory_fd is not None:
                os.close(directory_fd)
            os.close(parent)

    def _verify_lock(self, directory_fd, lock_fd, identity):
        info = _private_directory(directory_fd)
        if _inode(info) != (identity.directory_device, identity.directory_inode):
            _fail("STORE_IDENTITY", "目录与控制器收据不一致")
        _entry_matches(directory_fd, LOCK, lock_fd)
        if _inode(os.fstat(lock_fd)) != (identity.lock_device, identity.lock_inode):
            _fail("STORE_IDENTITY", "锁 inode 与控制器收据不一致；禁止重建锁")
        if _read(lock_fd) != {"store_id": identity.store_id}:
            _fail("STORE_IDENTITY", "锁的 store ID 不匹配")
        try:
            os.stat(BLOCKED, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        _fail("STORE_BLOCKED", "store 已被阻断，须离线核查；不得自动恢复")

    @contextmanager
    def _locked(self):
        if self._blocked:
            _fail("STORE_BLOCKED", "本实例已阻断；不得因阻断标志写入失败而继续")
        if type(self.identity) is not StoreIdentity:
            _fail("STORE_IDENTITY", "重开 store 必须显式提供控制器保存的身份收据")
        parent, name = _open_parent(self.path)
        directory_fd = lock_fd = state_fd = None
        try:
            directory_fd = os.open(name, _required_flags() | os.O_RDONLY | os.O_DIRECTORY, dir_fd=parent)
            try:
                info = _private_directory(directory_fd)
                if _inode(info) != (self.identity.directory_device, self.identity.directory_inode):
                    _fail("STORE_IDENTITY", "目录身份不匹配，不读取或认领其他 store")
                lock_fd = _open_file(directory_fd, LOCK, os.O_RDWR)
                if _inode(os.fstat(lock_fd)) != (self.identity.lock_device, self.identity.lock_inode):
                    _fail("STORE_IDENTITY", "锁 inode 已改变；不得在未知锁上等待或重建")
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                self._verify_lock(directory_fd, lock_fd, self.identity)
                state_fd = _open_file(directory_fd, STATE, os.O_RDONLY)
                _entry_matches(directory_fd, STATE, state_fd)
                state = _read(state_fd)
                if state.get("store_id") != self.identity.store_id:
                    _fail("STORE_IDENTITY", "状态 store ID 与控制器收据不一致")
            except (StoreIOError, OSError, ValueError):
                self._poison(directory_fd)
                raise
            yield directory_fd, lock_fd, state_fd, state
        finally:
            for fd in (state_fd, lock_fd, directory_fd, parent):
                if fd is not None:
                    os.close(fd)

    def read(self):
        with self._locked() as (directory_fd, lock_fd, state_fd, state):
            try:
                self._verify_lock(directory_fd, lock_fd, self.identity)
                _entry_matches(directory_fd, STATE, state_fd)
            except (StoreIOError, OSError):
                self._poison(directory_fd)
                raise
            return state

    def update(self, mutate):
        with self._locked() as (directory_fd, lock_fd, state_fd, state):
            result = mutate(state)  # 领域拒绝在此抛出：不提交、不改变请求账本。
            self._commit(directory_fd, lock_fd, state, old_fd=state_fd, identity=self.identity)
            return state, result

    def _replacement_not_committed(self, directory_fd, lock_fd, old_fd, original,
                                   temp, temp_fd, staged, identity):
        """仅在控制器独占目录/锁协议前提下确认没有发布新状态。

        不依赖 os.replace 的异常类型或返回值。初始化没有原状态 fd，不能做
        同等原状态证明，保守保留不确定性；任何检查失败也不能推断已回滚。
        """
        if old_fd is None:
            return False
        try:
            self._verify_lock(directory_fd, lock_fd, identity)
            _entry_matches(directory_fd, STATE, old_fd)
            _entry_matches(directory_fd, temp, temp_fd)
            if _contents(old_fd) != original or _contents(temp_fd) != staged:
                return False
            self._verify_lock(directory_fd, lock_fd, identity)
            _entry_matches(directory_fd, STATE, old_fd)
            _entry_matches(directory_fd, temp, temp_fd)
            return True
        except BaseException:
            return False

    def _commit(self, directory_fd, lock_fd, state, *, old_fd, identity):
        temp = ".pending-" + secrets.token_hex(16)
        temp_fd = None
        replacement_attempted = False
        confirmed_uncommitted = True
        renamed = False
        original = staged = None
        try:
            temp_fd = _open_file(directory_fd, temp, os.O_RDWR | os.O_CREAT | os.O_EXCL)
            with os.fdopen(os.dup(temp_fd), "w", encoding="utf-8") as handle:
                json.dump(state, handle, ensure_ascii=False, sort_keys=True, allow_nan=False)
                handle.write("\n")
                handle.flush()
            os.fsync(temp_fd)
            self._verify_lock(directory_fd, lock_fd, identity)
            if old_fd is None:
                try:
                    os.stat(STATE, dir_fd=directory_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    _fail("STORE_EXISTS", "初始化不允许覆盖已有状态")
            else:
                _entry_matches(directory_fd, STATE, old_fd)
            _entry_matches(directory_fd, temp, temp_fd)
            original = _contents(old_fd) if old_fd is not None else None
            staged = _contents(temp_fd)
            # 在进入调用前标记尝试；底层已替换后抛错时也不能谎称没有提交。
            replacement_attempted = True
            confirmed_uncommitted = False
            # 可信目录前提下的原子提交点；并非对任意同 UID 写者的安全 CAS。
            os.replace(temp, STATE, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
            renamed = True
            _entry_matches(directory_fd, STATE, temp_fd)
            self._verify_lock(directory_fd, lock_fd, identity)
            os.fsync(directory_fd)
        except BaseException as exc:
            if replacement_attempted:
                confirmed_uncommitted = not renamed and self._replacement_not_committed(
                    directory_fd, lock_fd, old_fd, original, temp, temp_fd, staged, identity)
                if not confirmed_uncommitted:
                    self._poison(directory_fd)
                    raise StoreCommitUncertain(
                        "COMMIT_UNCERTAIN", "replacement 已尝试且无法确认未提交；已阻断，不得自动重试或假称回滚"
                    ) from exc
            if isinstance(exc, StoreIOError) or (
                    isinstance(exc, OSError) and exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.ENOENT)):
                self._poison(directory_fd)
            raise
        finally:
            if temp_fd is not None:
                try:
                    if confirmed_uncommitted:
                        try:
                            _entry_matches(directory_fd, temp, temp_fd)
                            os.unlink(temp, dir_fd=directory_fd)
                        except (FileNotFoundError, StoreIOError):
                            pass  # 不清理被替换的未知目录项，不把它当作本次临时文件。
                finally:
                    os.close(temp_fd)
