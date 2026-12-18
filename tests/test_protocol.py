import json
from typing import Any, cast

import pytest

from praxismesh.core.protocol import (
    Attestation,
    CommandEnvelope,
    ExecutionGrant,
    decode_protocol,
)


def test_protocol_values_snapshot_json_and_reject_unsafe_numbers():
    command = CommandEnvelope("task.create", {"goal": ["a", 1]}, "key-1")
    assert command.payload == {"goal": ["a", 1]}
    assert decode_protocol(json.dumps(command.to_dict())).idempotency_key == "key-1"

    with pytest.raises(ValueError):
        CommandEnvelope("task.create", {"value": float("nan")}, "key-2")
    with pytest.raises(ValueError):
        CommandEnvelope("task.create", cast(dict[str, Any], {1: "not a JSON object key"}), "key-3")
    with pytest.raises(ValueError, match="重复字段"):
        decode_protocol('{"schema":"praxismesh.command/1","command":"x",'
                        '"command":"y","payload":{},"idempotency_key":"k"}')


def test_grant_and_attestation_keep_real_contracts():
    grant = ExecutionGrant("task_1", "workspace_1", "native", "read-only", "actor", "caller")
    assert grant.to_dict()["access"] == "read-only"
    with pytest.raises(ValueError):
        ExecutionGrant("task_1", "workspace_1", "native", cast(Any, "admin"), "actor", "caller")
    with pytest.raises(ValueError):
        Attestation("task_1", {" check ": "evidence"}, "actor")
    evidence = Attestation("task_1", {"check": "evidence"}, "actor")
    assert evidence.evidence == {"check": "evidence"}
