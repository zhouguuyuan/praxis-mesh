"""私有通道 broker 的离线内存协议原型，不连接 Claude 或任何执行器。

控制器须从协议之外提供 TrustedChannelBinding、可信时间和内存文档快照；
不能从请求、请求头或环境构造绑定。Python 类型/frozen 不是身份认证。
本模块不读写文件、不启动进程、不访问网络、不调用 OfflineController.run。
stage_write 仅暂存字符串，dispatch 仅暂存意图，seal 仅固定不可变批次。
真实进程、sandbox、可信身份、私有传输、运行时隔离和实际执行均未实现。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re
from threading import RLock
from typing import Mapping

from AgentOS.governance.authority import execution_policy as policy


BOUNDARY = (
    "仅离线内存模拟：真实进程、sandbox、可信身份、私有传输和实际执行均未实现；"
    "暂存/seal 不表示实际派发、落盘或 DONE。"
)
MAX_FRAME_BYTES = 64 * 1024  # 仅计算 UTF-8 JSON 载荷；前缀另占四字节。
MAX_DEPTH = 16
MAX_TEXT_BYTES = 8 * 1024
MAX_MESSAGES = 256
MAX_ACTIONS = 128
MAX_BATCH_BYTES = 256 * 1024
_AUTHORITY_FIELDS = frozenset({
    "role", "session", "session_id", "binding", "scope", "platform_verdict",
    "permission", "command", "env",
})
_FIELDS = {
    "read": frozenset({"path"}),
    "propose": frozenset({"text"}),
    "dispatch": frozenset({"target_task"}),
    "stage_write": frozenset({"path", "content"}),
}
_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")


class BrokerRejected(ValueError):
    """仅携带固定错误码，不回显不可信载荷或凭据。"""


def _reject(code):
    raise BrokerRejected(code)


def _depth_check(text):
    """解析前限制容器深度，忽略字符串内的括号；语法由 JSON 解析器检查。"""
    depth, quoted, escaped = 0, False, False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                _reject("JSON_TOO_DEEP")
        elif char in "]}":
            depth -= 1


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _reject("JSON_DUPLICATE_KEY")
        result[key] = value
    return result


def _constant(_):
    _reject("JSON_NONFINITE")


def _float(text):
    value = float(text)
    if not math.isfinite(value):
        _reject("JSON_NONFINITE")
    return value


def _unicode_check(value):
    if isinstance(value, str):
        try:
            value.encode("utf-8", errors="strict")
        except UnicodeError:
            _reject("JSON_INVALID_UNICODE")
    elif isinstance(value, dict):
        for key, item in value.items():
            _unicode_check(key)
            _unicode_check(item)
    elif isinstance(value, list):
        for item in value:
            _unicode_check(item)


def _parse(payload):
    try:
        text = payload.decode("utf-8", errors="strict")
    except UnicodeError:
        _reject("INVALID_UTF8")
    _depth_check(text)
    try:
        value = json.loads(text, object_pairs_hook=_pairs,
                           parse_constant=_constant, parse_float=_float)
    except BrokerRejected:
        raise
    except (ValueError, OverflowError, RecursionError):
        _reject("INVALID_JSON")
    _unicode_check(value)
    if type(value) is not dict:
        _reject("JSON_OBJECT_REQUIRED")
    return value


def decode_frame(frame: bytes) -> dict:
    """恰好一帧：四字节无符号大端长度 + 严格 UTF-8 JSON 对象；拒绝尾随字节。"""
    if type(frame) is not bytes:
        _reject("FRAME_TYPE")
    if len(frame) < 4:
        _reject("TRUNCATED_HEADER")
    length = int.from_bytes(frame[:4], "big")
    if not 1 <= length <= MAX_FRAME_BYTES:
        _reject("FRAME_LENGTH")
    if len(frame) < length + 4:
        _reject("TRUNCATED_PAYLOAD")
    if len(frame) != length + 4:
        _reject("TRAILING_BYTES")
    return _parse(frame[4:])


def encode_frame(value: dict) -> bytes:
    """响应也遵守相同的帧、深度、Unicode 和数值契约。"""
    if type(value) is not dict:
        _reject("JSON_OBJECT_REQUIRED")
    try:
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode("utf-8", errors="strict")
    except (ValueError, TypeError, OverflowError, RecursionError, UnicodeError):
        _reject("INVALID_JSON")
    if not 1 <= len(payload) <= MAX_FRAME_BYTES:
        _reject("FRAME_LENGTH")
    _parse(payload)
    return len(payload).to_bytes(4, "big") + payload


class FrameDecoder:
    """纯内存分帧器；不执行请求。EOF 必须调用 finish，错误后不可恢复。

    单个内部缓冲区至多 64KiB；feed 返回的帧仍须通过 decode_frame 校验 JSON。
    调用方不得把未完成的帧当成消息，也不能在解析错误后重同步继续执行。
    """

    def __init__(self):
        self._buffer = bytearray()
        self._length = None
        self._closed = False

    def feed(self, data: bytes) -> tuple[bytes, ...]:
        if self._closed:
            _reject("DECODER_CLOSED")
        if type(data) is not bytes:
            self._closed = True
            _reject("FRAME_TYPE")
        frames, offset = [], 0
        try:
            while offset < len(data):
                goal = 4 if self._length is None else self._length
                take = min(goal - len(self._buffer), len(data) - offset)
                self._buffer.extend(data[offset:offset + take])
                offset += take
                if len(self._buffer) != goal:
                    continue
                if self._length is None:
                    self._length = int.from_bytes(self._buffer, "big")
                    self._buffer.clear()
                    if not 1 <= self._length <= MAX_FRAME_BYTES:
                        _reject("FRAME_LENGTH")
                else:
                    frames.append(self._length.to_bytes(4, "big") + bytes(self._buffer))
                    self._length = None
                    self._buffer.clear()
        except BrokerRejected:
            self._closed = True
            self._buffer.clear()
            raise
        return tuple(frames)

    def finish(self):
        if self._closed:
            _reject("DECODER_CLOSED")
        self._closed = True
        if self._length is not None or self._buffer:
            self._buffer.clear()
            _reject("TRUNCATED_STREAM")


def _text(value, *, empty=False):
    if type(value) is not str or (not empty and not value):
        _reject("TEXT_INVALID")
    try:
        if len(value.encode("utf-8", errors="strict")) > MAX_TEXT_BYTES:
            _reject("TEXT_TOO_LARGE")
    except UnicodeError:
        _reject("JSON_INVALID_UNICODE")
    return value


def _path(value):
    """仅接受精确、规范的 POSIX 相对文件名；不规范化、不做目录/glob 扩权。"""
    if (type(value) is not str or not value or len(value) > 512
            or value != value.strip() or "\\" in value
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or any(c in value for c in "*?[]:{}")
            or any(part in ("", ".", "..") for part in value.split("/"))):
        _reject("PATH_INVALID")
    _text(value)
    return value


def _authority_check(value):
    if type(value) is dict:
        for key, item in value.items():
            if key in _AUTHORITY_FIELDS:
                _reject("AUTHORITY_FIELD_FORBIDDEN")
            _authority_check(item)
    elif type(value) is list:
        for item in value:
            _authority_check(item)


def _request(value):
    _authority_check(value)
    if set(value) != {"id", "method", "params"}:
        _reject("REQUEST_FIELDS")
    request_id, method, params = value["id"], value["method"], value["params"]
    if type(request_id) is not str or not _ID.fullmatch(request_id):
        _reject("REQUEST_ID")
    if type(method) is not str or method not in _FIELDS:
        _reject("UNKNOWN_METHOD")
    if type(params) is not dict or set(params) != _FIELDS[method]:
        _reject("PARAM_FIELDS")
    return request_id, method, params


@dataclass(frozen=True)
class TrustedChannelBinding:
    """仅由控制器经带外入口提供；read_paths 是额外的精确读取白名单。

    空白名单表示禁止读取。documents 的存在不授予读取权限。
    execution.scope 仍是写入/派发范围的唯一来源，不从请求推断角色。
    """

    execution: policy.ExecutionBinding
    controller: policy.ControllerSnapshot
    read_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class StagedAction:
    kind: str
    path: str | None = None
    content: str | None = None
    text: str | None = None
    target: policy.DispatchTarget | None = None


@dataclass(frozen=True)
class SealedBatch:
    """固定意图快照，不是执行或完成收据；本模块没有提交到执行器的入口。"""

    binding: policy.ExecutionBinding
    actions: tuple[StagedAction, ...]
    status: str = "SEALED_SIMULATION"
    boundary: str = BOUNDARY


class PrivateChannelBroker:
    """一个可信绑定对应一个内存通道和一个一次性批次。

    控制器入口：构造、update_controller、revoke、seal；都不对协议请求开放。
    请求入口只有 receive_frame。任何无效请求使通道 ABORTED，清空未 seal 意图；
    SEALED/ABORTED 均不可重开。锁只防止本进程竞态，不提供跨进程持久化/认证。
    """

    def __init__(self, *, trusted: TrustedChannelBinding,
                 documents: Mapping[str, str], now: float):
        self._lock = RLock()
        self._state = "OPEN"
        self._actions = []
        self._seen = set()
        self._batch_bytes = 0
        self._now_floor = -math.inf
        if (type(trusted) is not TrustedChannelBinding
                or type(trusted.execution) is not policy.ExecutionBinding
                or type(trusted.controller) is not policy.ControllerSnapshot
                or type(trusted.read_paths) is not tuple):
            _reject("TRUSTED_BINDING_INVALID")
        self._trusted = trusted
        self._snapshot = trusted.controller
        self._guard(now)
        binding = trusted.execution
        if (len(set(trusted.read_paths)) != len(trusted.read_paths)
                or any(_path(path) != path for path in trusted.read_paths)
                or any(_path(path) != path for path in binding.scope.write_paths)
                or len(set(binding.scope.write_paths)) != len(binding.scope.write_paths)):
            _reject("TRUSTED_SCOPE_INVALID")
        self._targets = {}
        for target in binding.scope.dispatch_targets:
            if (target.task_id in self._targets or target.task_id == binding.task_id
                    or target.role not in (policy.ExecutionRole.SUB, policy.ExecutionRole.VERIFIER)):
                _reject("TRUSTED_TARGET_INVALID")
            self._targets[target.task_id] = target
        if ((binding.role is not policy.ExecutionRole.SUPER and self._targets)
                or (binding.role is not policy.ExecutionRole.SUB and binding.scope.write_paths)):
            _reject("TRUSTED_ROLE_SCOPE_INVALID")
        self._documents = {}
        for path, content in documents.items():
            self._documents[_path(path)] = _text(content, empty=True)

    @property
    def state(self):
        with self._lock:
            return self._state

    def _abort(self):
        self._state = "ABORTED"
        self._actions.clear()
        self._batch_bytes = 0

    def _open(self):
        if self._state != "OPEN":
            _reject("CHANNEL_NOT_OPEN")

    def _operation(self, action, *, paths=(), target=None):
        b = self._trusted.execution
        return policy.Operation(b.project_id, b.session_id, b.task_id, b.plan_id,
                                b.plan_version, b.lease_generation, action, paths, target)

    def _guard(self, now, operation=None):
        if (type(now) not in (int, float)):
            _reject("TIME_INVALID")
        try:
            valid = math.isfinite(now) and now >= self._now_floor
        except OverflowError:
            valid = False
        if not valid:
            _reject("TIME_INVALID")
        self._now_floor = now
        decision = policy.evaluate(
            self._operation(policy.Action.READ) if operation is None else operation,
            binding=self._trusted.execution, controller=self._snapshot, now=now,
        )
        if decision.eligible is not True:
            _reject(decision.code)

    def update_controller(self, snapshot: policy.ControllerSnapshot):
        """控制器侧更新权威快照；DENY 立即终止，后续 ALLOW 不得复活通道。"""
        with self._lock:
            self._open()
            if type(snapshot) is not policy.ControllerSnapshot:
                self._abort()
                _reject("CONTROLLER_INVALID")
            self._snapshot = snapshot
            if snapshot.platform_verdict is policy.PlatformVerdict.DENY:
                self._abort()
                _reject("PLATFORM_DENIED")

    def revoke(self):
        """控制器侧终止未 seal 通道；不存在请求可调用的对应方法。"""
        with self._lock:
            self._open()
            self._abort()

    def receive_frame(self, frame: bytes, *, now: float) -> bytes:
        with self._lock:
            self._open()
            try:
                self._guard(now)
                request_id, method, params = _request(decode_frame(frame))
                if request_id in self._seen:
                    _reject("REQUEST_REPLAY")
                if len(self._seen) >= MAX_MESSAGES:
                    _reject("MESSAGE_LIMIT")
                action, data = self._prepare(method, params, now)
                if action is not None and (len(self._actions) >= MAX_ACTIONS
                                           or self._batch_bytes + len(frame) > MAX_BATCH_BYTES):
                    _reject("BATCH_LIMIT")
                status = {"read": "READ_SNAPSHOT", "propose": "PROPOSAL_STAGED",
                          "dispatch": "DISPATCH_STAGED", "stage_write": "WRITE_STAGED"}[method]
                response = encode_frame({"id": request_id, "status": status,
                                         "data": data, "boundary": BOUNDARY})
                # 全部校验与响应编码成功后才暂存；这里无执行、文件写入或 run 调用。
                self._seen.add(request_id)
                if action is not None:
                    self._actions.append(action)
                    self._batch_bytes += len(frame)
                return response
            except BrokerRejected:
                self._abort()
                raise

    def _prepare(self, method, params, now):
        role = self._trusted.execution.role
        if method == "read":
            path = _path(params["path"])
            if path not in self._trusted.read_paths:
                _reject("READ_OUT_OF_SCOPE")
            if path not in self._documents:
                _reject("SNAPSHOT_NOT_FOUND")
            return None, {"path": path, "content": self._documents[path]}
        if method == "propose":
            if role is not policy.ExecutionRole.SUPER:
                _reject("PROPOSE_ROLE_DENIED")
            text = _text(params["text"])
            return StagedAction("propose", text=text), {}
        if method == "dispatch":
            if role is not policy.ExecutionRole.SUPER:
                _reject("DISPATCH_ROLE_DENIED")
            task = params["target_task"]
            if type(task) is not str:
                _reject("TARGET_INVALID")
            target = self._targets.get(task)
            if target is None:
                _reject("TARGET_OUT_OF_SCOPE")
            self._guard(now, self._operation(policy.Action.DISPATCH, target=target))
            return StagedAction("dispatch", target=target), {}
        path, content = _path(params["path"]), _text(params["content"], empty=True)
        self._guard(now, self._operation(policy.Action.WRITE, paths=(path,)))
        return StagedAction("stage_write", path=path, content=content), {}

    def seal(self, *, now: float) -> SealedBatch:
        """仅控制器可调用一次；固定整个非空批次，不逐消息 run，不自动验收/DONE。"""
        with self._lock:
            self._open()
            try:
                self._guard(now)
                if not self._actions:
                    _reject("EMPTY_BATCH")
                batch = SealedBatch(self._trusted.execution, tuple(self._actions))
                self._state = "SEALED"
                self._actions.clear()
                return batch
            except BrokerRejected:
                self._abort()
                raise
