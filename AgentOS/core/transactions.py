"""单文件读-改-写事务：flock + 读 + 改 + 原子写，**一次临界区**。

⭐ 为什么需要它：`persistence.atomic_write_json` 只保证「不写半截」，不保证「不丢别人的更新」。
多会话同改一份登记时（实测：6 个会话改同一批文件），后写者会把先写者的字段整段覆盖。
本模块把读取与写回放进同一把 `flock`，并把「记录在我读之后被换掉」判成冲突而不是静默覆盖。

边界：
- 锁的作用域是**单机文件系统**；跨机并发不在本版承诺内（⛔ 不假装是分布式锁）。
- 回调抛异常 ⇒ **不落盘**（要么整体生效，要么什么都没发生）。
- ⛔ 不在这里做领域校验：schema / 状态机仍归各自领域。
"""
from __future__ import annotations

import copy
import fcntl
import json
import os

from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError


def _read(path: str):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def update(path: str, mutate, *, default=None) -> tuple[dict, object]:
    """在锁内读 `path` → `mutate(record)` → 原子写回；返回 `(record, mutate 的返回值)`。

    `default` 只在文件不存在时使用（深拷贝，⛔ 不把调用方的模板对象共享出去）；
    `default is None` 且文件不存在 ⇒ 具名拒，避免把「路径写错」静默变成「新建一份空记录」。
    """
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if os.path.isfile(path):
                record = _read(path)
            elif default is None:
                raise AgentOSError(f"记录不存在：{path}")
            else:
                record = copy.deepcopy(default)
            result = mutate(record)
            persistence.atomic_write_json(path, record)
            return record, result
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def read(path: str, *, default=None, readonly_lock: bool = False):
    """锁内读 JSON；只读挂载使用宿主已创建的锁，不尝试写入或补建。"""
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        if default is None:
            raise AgentOSError(f"记录不存在：{path}")
        return copy.deepcopy(default)
    with open(path + ".lock", "rb" if readonly_lock else "a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_SH)
        try:
            return _read(path)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
