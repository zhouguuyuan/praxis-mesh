"""只处理普通临时文件；隔离不是空间回收，也不代表业务任务已结束。"""
import contextlib
import ctypes
import errno
import fnmatch
import os
import stat
import time
from pathlib import Path

from ..config import PROTECTED_PARTS, ConfigError, native_path, validate_policy

TRASH_NAME = ".machinepilot-trash"
SECRET_SUFFIXES = {".key", ".pem", ".p12", ".pfx", ".gpg", ".sqlite", ".sqlite3", ".db"}
SECRET_NAMES = {"credentials.json", "instance.json", "id_rsa", "id_ed25519"}


def identity(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def protected(relative):
    path = Path(relative)
    return (bool((PROTECTED_PARTS | {TRASH_NAME}).intersection(path.parts))
            or any(part.startswith((".env", ".machinepilot-")) for part in path.parts)
            or path.name in SECRET_NAMES or path.suffix.lower() in SECRET_SUFFIXES
            or any(path.name.endswith(ext + tail) for ext in (".db", ".sqlite", ".sqlite3")
                   for tail in ("-wal", "-shm", "-journal")))


def matches(relative, patterns):
    return any(fnmatch.fnmatchcase(relative, pattern) or (pattern.startswith("**/") and fnmatch.fnmatchcase(relative, pattern[3:]))
               for pattern in patterns)


@contextlib.contextmanager
def directory(path):
    """从根逐层 openat，不接受任何祖先符号链接。"""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ConfigError("需要绝对、无上跳路径")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


def _rename_no_replace(source, target, source_fd, target_fd):
    # Linux 首版明确依赖 renameat2；没有原生不覆盖语义时阻断，不做有竞态的 exists+rename。
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise RuntimeError("系统缺少 renameat2，不能保证不覆盖，已保留文件")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(source_fd, os.fsencode(source), target_fd, os.fsencode(target), 1) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _fsync(source_fd, target_fd):
    os.fsync(source_fd)
    os.fsync(target_fd)


def _check_root(resource):
    root = native_path(resource["path"], "clean")
    validate_policy("clean", resource["policy"])
    if root.stat().st_uid != os.getuid():
        raise ConfigError("只能清理当前用户拥有的临时目录")
    return root


def plan(resource):
    root = _check_root(resource)
    policy = resource["policy"]
    selected = []
    examined = 0
    selected_bytes = 0
    skipped = 0
    deadline = time.monotonic() + policy["scan_seconds"]
    cutoff = time.time() - policy["retention_days"] * 86400
    device = root.stat().st_dev
    def failed(error):
        raise error
    try:
        with directory(root) as root_fd:
            # fwalk 的目录描述符避免普通祖先链接替换造成越界扫描。
            for base, dirs, files, fd in os.fwalk(".", topdown=True, follow_symlinks=False, dir_fd=root_fd, onerror=failed):
                prefix = Path(base)
                for name in list(dirs):
                    relative = str(prefix / name)
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if protected(relative) or matches(relative, policy["exclude"]) or stat.S_ISLNK(info.st_mode) or info.st_dev != device:
                        dirs.remove(name)
                        skipped += 1
                examined += len(dirs)
                for name in files:
                    examined += 1
                    if examined > policy["max_files"] or time.monotonic() > deadline:
                        return {"status": "incomplete", "reason": "扫描超过文件数或时间预算；不执行部分计划", "candidates": [], "examined": examined}
                    relative = str(prefix / name)
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if (protected(relative) or not matches(relative, policy["include"])
                            or matches(relative, policy["exclude"]) or not stat.S_ISREG(info.st_mode)
                            or info.st_dev != device or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mtime > cutoff):
                        skipped += 1
                        continue
                    selected_bytes += info.st_size
                    if selected_bytes > policy["max_bytes"]:
                        return {"status": "incomplete", "reason": "候选总字节超过预算；不执行部分计划", "candidates": [], "examined": examined}
                    selected.append({"relative_path": relative, "identity": identity(info), "bytes": info.st_size})
                if examined > policy["max_files"] or time.monotonic() > deadline:
                    return {"status": "incomplete", "reason": "扫描超过预算；不执行部分计划", "candidates": [], "examined": examined}
    except OSError as error:
        return {"status": "blocked", "reason": f"扫描失败，整项保留：{error}", "candidates": []}
    return {"status": "ready", "candidates": selected, "candidate_bytes": selected_bytes,
            "examined": examined, "skipped": skipped, "space_reclaimed_bytes": 0,
            "note": "仅隔离普通临时文件，不判断任务完成；隔离不会释放同盘空间"}


def _trash_directory(root, run_id):
    with directory(root) as root_fd:
        try:
            os.mkdir(TRASH_NAME, mode=0o700, dir_fd=root_fd)
        except FileExistsError:
            pass
        trash_fd = os.open(TRASH_NAME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
        try:
            info = os.fstat(trash_fd)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700 or info.st_dev != os.fstat(root_fd).st_dev:
                raise ConfigError("回收目录必须属于当前用户、权限0700且与源目录同盘")
            os.mkdir(run_id, mode=0o700, dir_fd=trash_fd)
        finally:
            os.close(trash_fd)
    return root / TRASH_NAME / run_id


def apply(resource, store, run_id, preview=None):
    if not resource["enabled"] or not resource["authorization"]["trash"]:
        raise ConfigError("未启用或未授权 trash；先明确授权资源")
    root = _check_root(resource)
    preview = plan(resource) if preview is None else preview
    if preview["status"] != "ready":
        return preview
    if not preview["candidates"]:
        return {**preview, "status": "success", "moved": 0}
    destination = _trash_directory(root, run_id)
    errors = []
    moved = 0
    for index, candidate in enumerate(preview["candidates"]):
        relative = Path(candidate["relative_path"])
        if relative.is_absolute() or ".." in relative.parts or protected(str(relative)):
            raise ConfigError("候选路径越权")
        target = destination / str(index)
        item_id = store.trash_add(run_id, resource["id"], root, str(relative), target, candidate["identity"])
        try:
            with directory(root / relative.parent) as source_fd, directory(destination) as target_fd:
                before = os.stat(relative.name, dir_fd=source_fd, follow_symlinks=False)
                if identity(before) != candidate["identity"] or not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                    raise ConfigError("候选在计划后发生变化，已保留")
                if before.st_dev != os.fstat(target_fd).st_dev:
                    raise ConfigError("源与回收区跨盘，拒绝复制后删除")
                _rename_no_replace(relative.name, target.name, source_fd, target_fd)
                _fsync(source_fd, target_fd)
                after = os.stat(target.name, dir_fd=target_fd, follow_symlinks=False)
                if identity(after) != candidate["identity"]:
                    # 发现并发替换时尽量原样送回；若原位置被占用则保留隔离对象并标记未知。
                    try:
                        _rename_no_replace(target.name, relative.name, target_fd, source_fd)
                        _fsync(source_fd, target_fd)
                    except OSError:
                        pass
                    raise ConfigError("移动期间对象改变，未删除数据；请检查回收记录")
                store.trash_update(item_id, "quarantined")
                moved += 1
        except (OSError, ValueError, RuntimeError) as error:
            # pending 不代表失败前无操作，保留以供 reconcile，不自动重放。
            store.trash_update(item_id, "pending", str(error))
            errors.append({"path": str(relative), "error": str(error)})
    return {"status": "partial" if errors else "success", "moved": moved, "errors": errors,
            "run_id": run_id, "space_reclaimed_bytes": 0, "recovery": "restore", "trash_path": str(destination)}


def restore(store, source_run_id):
    rows = store.trash_list(source_run_id)
    if not rows:
        raise ConfigError("没有该运行的回收记录")
    restored = 0
    errors = []
    for row in rows:
        if row["status"] == "restored":
            continue
        root = Path(row["root"])
        relative = Path(row["relative_path"])
        target = Path(row["destination"])
        if (relative.is_absolute() or ".." in relative.parts or protected(str(relative))
                or target.parent != root / TRASH_NAME / source_run_id or not target.name.isdecimal()):
            raise ConfigError("回收记录包含越界路径，拒绝恢复")
        try:
            with directory(target.parent) as trash_fd, directory(root / relative.parent) as original_fd:
                try:
                    quarantined = os.stat(target.name, dir_fd=trash_fd, follow_symlinks=False)
                except FileNotFoundError:
                    original = os.stat(relative.name, dir_fd=original_fd, follow_symlinks=False)
                    if identity(original) == row["identity"]:
                        store.trash_update(row["id"], "restored")
                        continue
                    raise ConfigError("回收对象不存在且原对象不匹配，需要手工核对")
                if identity(quarantined) != row["identity"] or not stat.S_ISREG(quarantined.st_mode):
                    raise ConfigError("回收对象已改变，保留现状")
                store.trash_update(row["id"], "restoring")
                _rename_no_replace(target.name, relative.name, trash_fd, original_fd)
                _fsync(trash_fd, original_fd)
                restored_info = os.stat(relative.name, dir_fd=original_fd, follow_symlinks=False)
                if identity(restored_info) != row["identity"]:
                    raise ConfigError("恢复期间对象改变，保留数据并等待核对")
                store.trash_update(row["id"], "restored")
                restored += 1
        except (OSError, ValueError, RuntimeError) as error:
            errors.append({"path": str(relative), "error": str(error), "errno": getattr(error, "errno", None)})
            store.trash_update(row["id"], "pending", str(error))
    return {"status": "partial" if errors else "success", "restored": restored, "errors": errors, "source_run_id": source_run_id}
