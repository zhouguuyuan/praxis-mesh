"""fake-only：只用内存字节、可信绑定 fixture、内存文档和本进程线程。

不调用 Claude、执行器、OfflineController.run、进程、网络或文件写入。
测试源码已提供；是否实际运行须由调用方另外报告，不由这些断言证明。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from threading import Barrier
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from AgentOS.coop import private_channel_broker as b
from AgentOS.governance.authority import execution_policy as p


A, CHILD, REVIEW = "task-a", "task-child", "task-review"
DOCUMENTS = {"src/a.py": "原始内容", "docs/spec.md": "只读规范", "other.py": "不可读"}


def trusted(role=p.ExecutionRole.SUB, reads=("src/a.py", "docs/spec.md")):
    targets = ((p.DispatchTarget("project", CHILD, p.ExecutionRole.SUB),
                p.DispatchTarget("project", REVIEW, p.ExecutionRole.VERIFIER))
               if role is p.ExecutionRole.SUPER else ())
    scope = p.ExecutionScope(("src/a.py",) if role is p.ExecutionRole.SUB else (), targets)
    binding = p.ExecutionBinding("project", role.value.lower(), A, "plan", 1, 1,
                                 role, scope, 100.0)
    return b.TrustedChannelBinding(binding, p.ControllerSnapshot(binding, p.PlatformVerdict.ALLOW), reads)


def broker(role=p.ExecutionRole.SUB, *, context=None, documents=None):
    return b.PrivateChannelBroker(trusted=trusted(role) if context is None else context,
                                  documents=DOCUMENTS if documents is None else documents, now=10.0)


def request(method="stage_write", params=None, request_id="r1", **extra):
    value = {"id": request_id, "method": method,
             "params": {"path": "src/a.py", "content": "暂存内容"} if params is None else params}
    value.update(extra)
    return b.encode_frame(value)


def raw(payload):
    return len(payload).to_bytes(4, "big") + payload


def send(channel, method="stage_write", params=None, request_id="r1", now=11.0):
    return b.decode_frame(channel.receive_frame(request(method, params, request_id), now=now))


def assert_aborted(channel):
    assert channel.state == "ABORTED"
    with pytest.raises(b.BrokerRejected, match="CHANNEL_NOT_OPEN"):
        channel.seal(now=12.0)


def test_exact_four_byte_big_endian_length_is_utf8_byte_count():
    frame = b.encode_frame({"文本": "中文😀"})
    assert frame[:4] == len(frame[4:]).to_bytes(4, "big")
    assert len(frame[4:]) > len(frame[4:].decode("utf-8"))
    assert b.decode_frame(frame) == {"文本": "中文😀"}


def test_64k_payload_is_inclusive_and_prefix_is_not_counted():
    prefix, suffix = b'{"x":"', b'"}'
    payload = prefix + b"x" * (b.MAX_FRAME_BYTES - len(prefix) - len(suffix)) + suffix
    assert len(payload) == 65536
    assert b.decode_frame(raw(payload))["x"] == "x" * (65536 - 8)
    assert len(b.encode_frame(b.decode_frame(raw(payload)))) == 65540
    with pytest.raises(b.BrokerRejected, match="FRAME_LENGTH"):
        b.decode_frame(raw(payload + b" "))


@pytest.mark.parametrize("frame,code", [
    (b"", "TRUNCATED_HEADER"), (b"\x00\x00\x00", "TRUNCATED_HEADER"),
    ((0).to_bytes(4, "big"), "FRAME_LENGTH"),
    ((65537).to_bytes(4, "big"), "FRAME_LENGTH"),
    ((2**32 - 1).to_bytes(4, "big"), "FRAME_LENGTH"),
    ((10).to_bytes(4, "big") + b"{}", "TRUNCATED_PAYLOAD"),
    (raw(b"{}") + b"\x00", "TRAILING_BYTES"),
    (raw(b"{}") + raw(b"{}"), "TRAILING_BYTES"),
    (b"{}\n", "TRUNCATED_HEADER"),
])
def test_strict_frame_rejections(frame, code):
    with pytest.raises(b.BrokerRejected, match=code):
        b.decode_frame(frame)


@pytest.mark.parametrize("payload,code", [
    (b'{"x":1,"x":2}', "JSON_DUPLICATE_KEY"),
    (b'{"x":{"y":1,"y":2}}', "JSON_DUPLICATE_KEY"),
    (b'{"role":1,"r\\u006fle":2}', "JSON_DUPLICATE_KEY"),
    (b'{"x":"\xff"}', "INVALID_UTF8"),
    (b'{"x":"\xc0\xaf"}', "INVALID_UTF8"),
    (b'{"x":"\xed\xa0\x80"}', "INVALID_UTF8"),
    (b'{"x":"\\ud800"}', "JSON_INVALID_UNICODE"),
    (b'{"\\udfff":1}', "JSON_INVALID_UNICODE"),
    (b'{"x":NaN}', "JSON_NONFINITE"),
    (b'{"x":Infinity}', "JSON_NONFINITE"),
    (b'{"x":-Infinity}', "JSON_NONFINITE"),
    (b'{"x":1e9999}', "JSON_NONFINITE"),
    (b'{"x":-1e9999}', "JSON_NONFINITE"),
    (b'{"x":', "INVALID_JSON"),
    (b'{"x":1,}', "INVALID_JSON"),
    (b'{}{}', "INVALID_JSON"),
    (b'\xef\xbb\xbf{}', "INVALID_JSON"),
    (b'[]', "JSON_OBJECT_REQUIRED"),
    (b'null', "JSON_OBJECT_REQUIRED"),
])
def test_strict_json_rejections(payload, code):
    with pytest.raises(b.BrokerRejected, match=code):
        b.decode_frame(raw(payload))


def test_depth_limit_before_json_parser_and_quoted_brackets_are_not_containers():
    allowed = b'{"x":' + b"[" * (b.MAX_DEPTH - 1) + b"0" + b"]" * (b.MAX_DEPTH - 1) + b"}"
    assert isinstance(b.decode_frame(raw(allowed)), dict)
    excessive = b'{"x":' + b"[" * b.MAX_DEPTH + b"0" + b"]" * b.MAX_DEPTH + b"}"
    with pytest.raises(b.BrokerRejected, match="JSON_TOO_DEEP"):
        b.decode_frame(raw(excessive))
    text = '"' + "[" * 100 + "\\" + "]" * 100
    assert b.decode_frame(b.encode_frame({"text": text})) == {"text": text}


@pytest.mark.parametrize("value", [{"x": float("nan")}, {"x": float("inf")}, {"x": "\ud800"}])
def test_response_encoder_cannot_emit_invalid_numbers_or_unicode(value):
    with pytest.raises(b.BrokerRejected):
        b.encode_frame(value)


def test_incremental_decoder_handles_every_split_and_multiple_frames():
    frames = (b.encode_frame({"a": "中文"}), b.encode_frame({"b": 2}))
    wire = b"".join(frames)
    for split in range(len(wire) + 1):
        decoder = b.FrameDecoder()
        assert decoder.feed(wire[:split]) + decoder.feed(wire[split:]) == frames
        decoder.finish()
    decoder = b.FrameDecoder()
    collected = ()
    for byte in wire:
        collected += decoder.feed(bytes([byte]))
    decoder.finish()
    assert collected == frames


@pytest.mark.parametrize("tail", [b"\x00", b"\x00\x00\x00", (5).to_bytes(4, "big"), raw(b"{}")[:-1]])
def test_decoder_eof_rejects_truncation_and_cannot_resume(tail):
    decoder = b.FrameDecoder()
    decoder.feed(tail)
    with pytest.raises(b.BrokerRejected, match="TRUNCATED_STREAM"):
        decoder.finish()
    with pytest.raises(b.BrokerRejected, match="DECODER_CLOSED"):
        decoder.feed(b"{}")


def test_decoder_rejects_oversize_prefix_without_waiting_for_body():
    decoder = b.FrameDecoder()
    with pytest.raises(b.BrokerRejected, match="FRAME_LENGTH"):
        decoder.feed((65537).to_bytes(4, "big"))
    with pytest.raises(b.BrokerRejected, match="DECODER_CLOSED"):
        decoder.feed(b"{}")


@pytest.mark.parametrize("field", ["role", "session", "session_id", "binding", "scope", "platform_verdict", "permission", "command", "env"])
@pytest.mark.parametrize("location", ["envelope", "params", "nested"])
def test_request_cannot_self_assert_authority_at_any_structured_level(field, location):
    channel = broker()
    params = {"path": "src/a.py", "content": "data"}
    extra = {}
    if location == "envelope":
        extra[field] = "forged"
    elif location == "params":
        params[field] = "forged"
    else:
        params["content"] = [{field: "forged"}]
    with pytest.raises(b.BrokerRejected, match="AUTHORITY_FIELD_FORBIDDEN"):
        channel.receive_frame(request(params=params, **extra), now=11.0)
    assert_aborted(channel)


@pytest.mark.parametrize("method", ["seal", "run", "complete", "execute", "update_controller", "revoke", "READ", "unknown"])
def test_controller_entrypoints_and_unknown_methods_are_not_wire_methods(method):
    channel = broker()
    with pytest.raises(b.BrokerRejected, match="UNKNOWN_METHOD"):
        channel.receive_frame(request(method, {}), now=11.0)
    assert_aborted(channel)


@pytest.mark.parametrize("payload", [
    b'{"id":"r","method":"read","params":{"path":"src/a.py"},"extra":1}',
    b'{"id":"r","method":"read","params":{"path":"src/a.py","extra":1}}',
    b'{"id":"r","method":"read","params":{}}',
    b'{"id":true,"method":"read","params":{"path":"src/a.py"}}',
    b'{"id":"r","method":[],"params":{}}',
    b'{"id":"r","method":"stage_write","params":{"path":"src/a.py","content":{}}}',
    b'{"id":"r","method":"read","params":{"path":"src/a.py","path":"other.py"}}',
])
def test_unknown_fields_wrong_types_and_duplicate_params_abort(payload):
    channel = broker()
    with pytest.raises(b.BrokerRejected):
        channel.receive_frame(raw(payload), now=11.0)
    assert_aborted(channel)


@pytest.mark.parametrize("role", list(p.ExecutionRole))
def test_read_whitelist_applies_to_every_role_and_only_returns_fake_snapshot(role):
    channel = broker(role)
    response = send(channel, "read", {"path": "src/a.py"})
    assert response["status"] == "READ_SNAPSHOT"
    assert response["data"] == {"path": "src/a.py", "content": "原始内容"}
    with pytest.raises(b.BrokerRejected, match="READ_OUT_OF_SCOPE"):
        send(channel, "read", {"path": "other.py"}, request_id="r2")
    assert_aborted(channel)


def test_empty_read_whitelist_is_deny_not_full_project_access():
    channel = broker(context=trusted(reads=()))
    with pytest.raises(b.BrokerRejected, match="READ_OUT_OF_SCOPE"):
        send(channel, "read", {"path": "src/a.py"})


def test_missing_snapshot_does_not_fall_back_to_real_filesystem():
    channel = broker(documents={})
    with pytest.raises(b.BrokerRejected, match="SNAPSHOT_NOT_FOUND"):
        send(channel, "read", {"path": "src/a.py"})


@pytest.mark.parametrize("path", ["other.py", "src", "src/a.py/child"])
def test_sub_write_is_exact_file_scope(path):
    channel = broker()
    with pytest.raises(b.BrokerRejected, match="WRITE_OUT_OF_SCOPE"):
        send(channel, params={"path": path, "content": "no"})
    assert_aborted(channel)


@pytest.mark.parametrize("path", ["/src/a.py", "../src/a.py", "src/../src/a.py", "./src/a.py",
                                      "src//a.py", "src/./a.py", "src/a.py/", "src\\a.py",
                                      "src/*.py", "src/a.py\x00", "src/a.py\n", " src/a.py"])
def test_no_path_normalization_directory_glob_or_traversal_expansion(path):
    channel = broker()
    with pytest.raises(b.BrokerRejected, match="PATH_INVALID"):
        send(channel, params={"path": path, "content": "no"})


@pytest.mark.parametrize("role", [p.ExecutionRole.SUPER, p.ExecutionRole.VERIFIER])
def test_super_and_verifier_cannot_stage_writes(role):
    channel = broker(role)
    with pytest.raises(b.BrokerRejected, match="WRITE_ROLE_DENIED"):
        send(channel)
    assert_aborted(channel)


@pytest.mark.parametrize("role", [p.ExecutionRole.SUB, p.ExecutionRole.VERIFIER])
@pytest.mark.parametrize("method,params,code", [
    ("propose", {"text": "计划"}, "PROPOSE_ROLE_DENIED"),
    ("dispatch", {"target_task": CHILD}, "DISPATCH_ROLE_DENIED"),
])
def test_sub_cannot_delegate_and_verifier_remains_read_only(role, method, params, code):
    channel = broker(role)
    with pytest.raises(b.BrokerRejected, match=code):
        send(channel, method, params)
    assert_aborted(channel)


def test_super_proposals_and_dispatch_are_staged_intents_not_planned_or_executed():
    channel = broker(p.ExecutionRole.SUPER)
    assert send(channel, "propose", {"text": "拆分并交给 Sub"})["status"] == "PROPOSAL_STAGED"
    response = send(channel, "dispatch", {"target_task": CHILD}, request_id="r2")
    assert response["status"] == "DISPATCH_STAGED"
    assert channel.state == "OPEN"
    batch = channel.seal(now=12.0)
    assert batch.status == "SEALED_SIMULATION"
    assert tuple(action.kind for action in batch.actions) == ("propose", "dispatch")
    assert batch.actions[1].target == trusted(p.ExecutionRole.SUPER).execution.scope.dispatch_targets[0]
    assert batch.actions[1].target.role is p.ExecutionRole.SUB
    assert "不表示实际派发" in batch.boundary


@pytest.mark.parametrize("task", [A, "other-task", "other-project/task-child"])
def test_super_cannot_dispatch_outside_trusted_targets(task):
    channel = broker(p.ExecutionRole.SUPER)
    with pytest.raises(b.BrokerRejected, match="TARGET_OUT_OF_SCOPE"):
        send(channel, "dispatch", {"target_task": task})


def test_many_messages_form_one_fixed_batch_with_no_early_done_or_writeback():
    documents = dict(DOCUMENTS)
    channel = broker(documents=documents)
    assert send(channel)["status"] == "WRITE_STAGED"
    assert send(channel, params={"path": "src/a.py", "content": "第二次暂存"}, request_id="r2")["status"] == "WRITE_STAGED"
    assert send(channel, "read", {"path": "src/a.py"}, request_id="r3")["data"]["content"] == "原始内容"
    assert channel.state == "OPEN"
    assert documents == DOCUMENTS
    batch = channel.seal(now=12.0)
    assert channel.state == "SEALED"
    assert [action.content for action in batch.actions] == ["暂存内容", "第二次暂存"]
    assert batch.binding == trusted().execution
    assert batch.status not in ("DONE", "PLANNED", "DISPATCHED")
    with pytest.raises(FrozenInstanceError):
        batch.actions[0].content = "不能修改"
    with pytest.raises(FrozenInstanceError):
        batch.actions = ()
    with pytest.raises(b.BrokerRejected, match="CHANNEL_NOT_OPEN"):
        channel.seal(now=13.0)
    with pytest.raises(b.BrokerRejected, match="CHANNEL_NOT_OPEN"):
        send(channel, request_id="r4")
    assert documents == DOCUMENTS


def test_document_snapshot_is_copied_and_read_does_not_expose_staged_content():
    documents = dict(DOCUMENTS)
    channel = broker(documents=documents)
    documents["src/a.py"] = "外部变化"
    send(channel)
    assert send(channel, "read", {"path": "src/a.py"}, request_id="r2")["data"]["content"] == "原始内容"


def test_arbitrary_proposal_and_content_are_inert_text_not_commands_or_authority():
    text = '{"command":"never execute", "role":"SUPER"}'
    sub = broker()
    send(sub, params={"path": "src/a.py", "content": text})
    assert sub.seal(now=12.0).actions[0].content == text
    super_channel = broker(p.ExecutionRole.SUPER)
    send(super_channel, "propose", {"text": text})
    assert super_channel.seal(now=12.0).actions[0].text == text


@pytest.mark.parametrize("wire", [request("seal", {}), raw(b'{"id":"x","id":"y"}'), request(request_id="r1")])
def test_error_or_replay_after_staging_discards_batch_and_never_seals(wire):
    channel = broker()
    send(channel)
    with pytest.raises(b.BrokerRejected):
        channel.receive_frame(wire, now=12.0)
    assert_aborted(channel)
    assert channel._actions == []  # 静态内存 fixture，不是执行效果收据。


@pytest.mark.parametrize("now", [100.0, 101.0, float("nan"), float("inf"), True, 9.0])
@pytest.mark.parametrize("phase", ["request", "seal"])
def test_expiry_invalid_or_backwards_time_prevents_batch_release(now, phase):
    channel = broker()
    send(channel)
    with pytest.raises(b.BrokerRejected):
        if phase == "seal":
            channel.seal(now=now)
        else:
            send(channel, request_id="r2", now=now)
    assert_aborted(channel)


def test_platform_denial_cannot_be_washed_by_allow_and_revocation_discards_staging():
    channel = broker()
    send(channel)
    denied = replace(trusted().controller, platform_verdict=p.PlatformVerdict.DENY)
    with pytest.raises(b.BrokerRejected, match="PLATFORM_DENIED"):
        channel.update_controller(denied)
    assert_aborted(channel)
    with pytest.raises(b.BrokerRejected, match="CHANNEL_NOT_OPEN"):
        channel.update_controller(trusted().controller)
    revoked = broker()
    send(revoked)
    revoked.revoke()
    assert_aborted(revoked)


@pytest.mark.parametrize("change", [{"project_id": "other"}, {"plan_version": 2}, {"lease_generation": 2},
                                      {"session_id": "other"}, {"role": p.ExecutionRole.VERIFIER}])
def test_changed_authority_snapshot_cannot_seal_stale_batch(change):
    channel = broker()
    send(channel)
    channel.update_controller(replace(trusted().controller,
                                      current_binding=replace(trusted().execution, **change)))
    with pytest.raises(b.BrokerRejected, match="BINDING_MISMATCH"):
        channel.seal(now=12.0)
    assert_aborted(channel)


@pytest.mark.parametrize("verdict", [p.PlatformVerdict.DENY, p.PlatformVerdict.UNKNOWN])
def test_unconfirmed_initial_platform_snapshot_never_opens(verdict):
    context = trusted()
    context = replace(context, controller=replace(context.controller, platform_verdict=verdict))
    with pytest.raises(b.BrokerRejected):
        broker(context=context)


def test_inconsistent_role_scopes_are_not_accepted_as_extra_capabilities():
    context = trusted(p.ExecutionRole.VERIFIER)
    forged = replace(context.execution, scope=p.ExecutionScope(("src/a.py",)))
    context = replace(context, execution=forged, controller=p.ControllerSnapshot(forged, p.PlatformVerdict.ALLOW))
    with pytest.raises(b.BrokerRejected, match="TRUSTED_ROLE_SCOPE_INVALID"):
        broker(context=context)


def test_empty_batch_including_read_only_session_is_not_completion():
    channel = broker(p.ExecutionRole.VERIFIER)
    send(channel, "read", {"path": "src/a.py"})
    with pytest.raises(b.BrokerRejected, match="EMPTY_BATCH"):
        channel.seal(now=12.0)
    assert_aborted(channel)


def test_staging_limits_are_fail_closed(monkeypatch):
    monkeypatch.setattr(b, "MAX_ACTIONS", 1)
    channel = broker()
    send(channel)
    with pytest.raises(b.BrokerRejected, match="BATCH_LIMIT"):
        send(channel, request_id="r2")
    assert_aborted(channel)


def test_total_bytes_message_count_and_text_byte_limits(monkeypatch):
    channel = broker()
    monkeypatch.setattr(b, "MAX_BATCH_BYTES", len(request()) - 1)
    with pytest.raises(b.BrokerRejected, match="BATCH_LIMIT"):
        send(channel)
    assert_aborted(channel)
    monkeypatch.setattr(b, "MAX_MESSAGES", 1)
    channel = broker()
    send(channel, "read", {"path": "src/a.py"})
    with pytest.raises(b.BrokerRejected, match="MESSAGE_LIMIT"):
        send(channel, "read", {"path": "src/a.py"}, request_id="r2")
    assert_aborted(channel)
    channel = broker()
    with pytest.raises(b.BrokerRejected, match="TEXT_TOO_LARGE"):
        send(channel, params={"path": "src/a.py", "content": "中" * 3000})
    assert_aborted(channel)


def test_two_controller_seals_have_exactly_one_winner():
    channel = broker()
    send(channel)
    barrier = Barrier(2)
    def seal_once():
        barrier.wait(timeout=5)
        try:
            return channel.seal(now=12.0)
        except b.BrokerRejected as error:
            return str(error)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: seal_once(), range(2)))
    assert sum(isinstance(result, b.SealedBatch) for result in results) == 1
    assert results.count("CHANNEL_NOT_OPEN") == 1
    assert channel.state == "SEALED"


def test_unimplemented_runtime_boundary_is_explicit():
    for term in ("真实进程", "sandbox", "可信身份", "实际执行", "DONE"):
        assert term in b.BOUNDARY
    assert "不调用 OfflineController.run" in b.__doc__
    assert "Python 类型/frozen 不是身份认证" in b.__doc__
    assert not hasattr(b, "main")
    assert not hasattr(b, "runner")
    assert not hasattr(b.PrivateChannelBroker, "run")
