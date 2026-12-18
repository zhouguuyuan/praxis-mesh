import threading

import pytest

from praxismesh.commands import CommandAlreadyFailed, CommandBus, CommandConflict, CommandInFlight
from praxismesh.core.protocol import CommandEnvelope
from praxismesh.core.store import Store


def test_command_bus_retries_applied_result_and_rejects_conflicts(tmp_path):
    with Store(tmp_path / "data") as store:
        bus = CommandBus(store)
        first = CommandEnvelope("demo", {"task_id": "task_1", "value": 1}, "same-key")
        assert bus.dispatch(first, lambda _: {"ok": True}) == {"ok": True}
        assert bus.dispatch(first, lambda _: {"ok": False}) == {"ok": True}
        conflicting = CommandEnvelope("demo", {"task_id": "task_1", "value": 2}, "same-key")
        with pytest.raises(CommandConflict):
            bus.dispatch(conflicting, lambda _: {"ok": False})


def test_command_failure_is_durable_and_not_replayed(tmp_path):
    calls = []
    with Store(tmp_path / "data") as store:
        bus = CommandBus(store)
        envelope = CommandEnvelope("demo", {}, "failed-key")

        def fail(_):
            calls.append(True)
            raise RuntimeError("native state unknown")

        with pytest.raises(RuntimeError, match="unknown"):
            bus.dispatch(envelope, fail)
        with pytest.raises(CommandAlreadyFailed, match="unknown"):
            bus.dispatch(envelope, lambda _: calls.append(True))
        assert len(calls) == 1
        assert bus.get("failed-key").status == "failed"


def test_two_connections_reserve_one_command(tmp_path):
    home = tmp_path / "data"
    with Store(home):
        pass
    second_store = Store(home)
    entered = threading.Event()
    release = threading.Event()
    result = []
    envelope = CommandEnvelope("demo", {}, "race-key")

    def first_handler(_):
        entered.set()
        assert release.wait(2)
        return {"owner": "first"}

    def run_first():
        with Store(home) as first_store:
            result.append(CommandBus(first_store).dispatch(envelope, first_handler))

    thread = threading.Thread(target=run_first)
    thread.start()
    assert entered.wait(2)
    try:
        with second_store:
            with pytest.raises(CommandInFlight):
                CommandBus(second_store).dispatch(envelope, lambda _: {"owner": "second"})
    finally:
        release.set()
        thread.join(2)
    assert result == [{"owner": "first"}]
