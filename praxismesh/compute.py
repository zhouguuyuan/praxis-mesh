"""同步本机计算：资源与租约归 resource_budget，基准与剖析归 MachinePilot。"""
from __future__ import annotations

import contextlib
import math
import os
import threading
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from .resource_budget import (
    Admission,
    AdmissionBusy,
    AdmissionError,
    _host_resources,
    default_state_dir,
    snapshot,
)

T = TypeVar('T')
_THREAD_KEYS = (
    'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS',
    'NUMBA_NUM_THREADS', 'POLARS_MAX_THREADS', 'RAYON_NUM_THREADS', 'BLIS_NUM_THREADS',
    'VECLIB_MAXIMUM_THREADS',
)
# 只在获取环境快照和登记使用者时串行；进程内回调与父租约仅允许同线程嵌套。
_environment = threading.Lock()
_exclusive_owner: int | None = None
_environment_users = 0


@dataclass(frozen=True)
class ComputeRequest:
    cpu: int
    memory_mb: int
    timeout: float = 0.0
    label: str = 'praxismesh-compute'
    minimum_cpu: int | None = None
    minimum_memory_mb: int | None = None

    def __post_init__(self) -> None:
        for key in ('cpu', 'memory_mb'):
            value = getattr(self, key)
            if type(value) is not int or value < 1:
                raise ValueError(f'{key} 必须是正整数')
            minimum = getattr(self, 'minimum_' + key)
            if minimum is not None and (type(minimum) is not int or not 1 <= minimum <= value):
                raise ValueError(f'minimum_{key} 必须是 1 到 {value} 的整数')
        if type(self.timeout) not in (int, float) or not math.isfinite(self.timeout) or self.timeout < 0:
            raise ValueError('timeout 必须是有限非负数')


@dataclass(frozen=True)
class ComputeAllocation:
    cpu: int
    memory_mb: int
    cpu_ids: tuple[int, ...]
    thread_environment: Mapping[str, str]
    pass_fds: tuple[int, ...]

    def to_dict(self) -> dict[str, Any]:
        return {'cpu': self.cpu, 'memory_mb': self.memory_mb, 'cpu_ids': list(self.cpu_ids),
                'thread_environment': dict(self.thread_environment)}


def host_status(*, state_dir: Path | None = None) -> dict[str, Any]:
    return snapshot(state_dir or default_state_dir())


def thread_environment(cpu: int, inherited: Mapping[str, str] | None = None) -> dict[str, str]:
    if type(cpu) is not int or cpu <= 0:
        raise ValueError('cpu 必须是正整数')
    result = {}
    for key in _THREAD_KEYS:
        limits = (inherited or {}).get(key, str(cpu)).split(',')
        width = min(cpu, *(int(limit) for limit in limits))
        if width < 1:
            raise ValueError(f'{key} 不是正线程数')
        result[key] = str(width)
    return result


@dataclass(frozen=True)
class ProcessBudget:
    """只供本次启动使用；宿主环境和父租约描述符不得写入持久收据。"""
    allocation: ComputeAllocation
    env: dict[str, str] = field(repr=False)
    bind_child: Callable[[int], None] = field(repr=False)


@contextlib.contextmanager
def _job_environment(child_process: bool):
    global _environment_users, _exclusive_owner
    with _environment:
        inherited = 'CQ_BATCH_ADMISSION_FD' in os.environ or 'CQ_BATCH_ADMISSION_PATH' in os.environ
        exclusive = not child_process or inherited
        if (_exclusive_owner not in (None, threading.get_ident()) or
                (exclusive and _environment_users and _exclusive_owner is None)):
            raise AdmissionBusy('进程内计算环境或父租约不能由并发任务共用')
        source = os.environ.copy()
        if exclusive:
            _exclusive_owner = threading.get_ident()
        _environment_users += 1
    try:
        yield inherited, source
    finally:
        with _environment:
            _environment_users -= 1
            if not _environment_users:
                _exclusive_owner = None


@contextlib.contextmanager
def _reserve(request, state_dir, resource_reader, *, child_process):
    root = state_dir or default_state_dir()
    with _job_environment(child_process) as (inherited, source), contextlib.ExitStack() as stack:
        if inherited:
            lease = Admission.inherited(root, request.cpu, request.memory_mb)
            if lease is None:
                raise AdmissionError('无法验证父租约，请核对资源池路径和继承的 FD')
            if (lease.minimum_cpu < (request.minimum_cpu or 1) or
                    lease.minimum_memory_mb < (request.minimum_memory_mb or 1) or
                    lease.memory_mb < request.memory_mb):
                raise AdmissionError('父租约当前容量或最低承诺不足')
        else:
            lease = Admission(root, request.cpu, request.memory_mb, 2048, resource_reader or _host_resources,
                              label=request.label, minimum_cpu=request.minimum_cpu,
                              minimum_memory_mb=request.minimum_memory_mb, child_process=child_process)
        stack.enter_context(lease.acquire(timeout=request.timeout))
        ids = lease.allocated_cpu_ids
        if lease.borrowed:
            allowed = os.sched_getaffinity(0)
            ids = tuple(i for i in ids if i in allowed)[:lease.cpu]
            if len(ids) < lease.cpu:
                raise AdmissionError('父租约与当前 CPU 亲和性不一致')
            if set(ids) != allowed:
                os.sched_setaffinity(0, ids)
                stack.callback(os.sched_setaffinity, 0, allowed)
        if len(ids) != lease.cpu:
            raise AdmissionError('无法核实分配的 CPU 数量')
        yield lease, ids, source, thread_environment(lease.cpu, source)


@contextlib.contextmanager
def process_budget(request: ComputeRequest, *, pass_lease: bool = False) -> Generator[ProcessBudget, None, None]:
    """按启动线程分配亲和性，仅显式向子进程传递线程上限，不改宿主环境。"""
    with _reserve(request, None, None, child_process=True) as (lease, ids, source, env):
        source.update(env)
        if pass_lease:
            source.update(lease.lease_environment())
        else:
            source.pop('CQ_BATCH_ADMISSION_FD', None)
            source.pop('CQ_BATCH_ADMISSION_PATH', None)
        allocation = ComputeAllocation(lease.cpu, lease.memory_mb, ids, env, lease.pass_fds() if pass_lease else ())
        yield ProcessBudget(allocation, source, lease.bind_child)


@contextlib.contextmanager
def admit(request: ComputeRequest, *, state_dir: Path | None = None,
          resource_reader: Callable[[], Any] | None = None) -> Generator[ComputeAllocation, None, None]:
    """仅可信同步 Python 回调需要临时覆盖并恢复本进程的线程变量。"""
    with _reserve(request, state_dir, resource_reader, child_process=False) as (lease, ids, _, env), \
            contextlib.ExitStack() as stack:
        for key, value in env.items():
            if key in os.environ:
                stack.callback(os.environ.__setitem__, key, os.environ[key])
            else:
                stack.callback(os.environ.pop, key, None)
            os.environ[key] = value
        yield ComputeAllocation(lease.cpu, lease.memory_mb, ids, env, lease.pass_fds())


def run(callback: Callable[[], T], request: ComputeRequest, *, state_dir: Path | None = None,
        resource_reader: Callable[[], Any] | None = None) -> T:
    """仅运行一次可信宿主同步操作，不从任务文本导入代码。"""
    with admit(request, state_dir=state_dir, resource_reader=resource_reader):
        return callback()
