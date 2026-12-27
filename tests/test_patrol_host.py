"""PatrolHost 的有头宿主绑定与监听生命周期回归。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from praxismesh.patrol_host import PatrolHost


@dataclass
class Agent:
    id: str
    capabilities: tuple[str, ...] = ("headed-super",)


class Organization:
    def __init__(self):
        self.on_patrol_claim: Any = None
        self.agents = {"agent-a": Agent("agent-a"), "agent-b": Agent("agent-b")}

    def get_agent(self, agent_id):
        return self.agents[agent_id]


class Patrol:
    def __init__(self, *, failure=None):
        self.calls = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.failure = failure

    async def watch(self, execution_id, token, *, turn_lock, wake):
        self.calls.append(("watch", execution_id, token, turn_lock, wake))
        self.started.set()
        if self.failure is not None:
            raise self.failure
        await self.release.wait()

    async def watch_acp(self, execution_id, token, *, turn_lock, connection, session_id):
        self.calls.append(("watch_acp", execution_id, token, turn_lock, connection, session_id))
        self.started.set()
        await self.release.wait()


class API:
    def __init__(self, patrol=None):
        self.organization = Organization()
        self.patrol = patrol or Patrol()


async def yield_until(predicate):
    for _ in range(100):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition was not observed")


def execution(identity="execution-a", agent_id="agent-a"):
    return SimpleNamespace(id=identity, token=7, agent_id=agent_id)


def test_claim_starts_one_watcher_and_context_exit_cleans_it_up():
    async def scenario():
        api = API()
        lock = asyncio.Lock()
        async with PatrolHost(api, turn_lock=lock, wake=lambda _: True) as host:
            task = api.organization.on_patrol_claim(execution())
            await api.patrol.started.wait()
            assert task is host.watch_task
            assert host.watch_status == "running"
            assert api.patrol.calls[0][:3] == ("watch", "execution-a", 7)
        assert task.cancelled()
        assert host.watch_status == "stopped"
        assert api.organization.on_patrol_claim is None

    asyncio.run(scenario())


def test_same_claim_is_idempotent_and_different_agent_is_rejected():
    async def scenario():
        api = API()
        async with PatrolHost(api, turn_lock=asyncio.Lock(), wake=lambda _: True) as host:
            first = api.organization.on_patrol_claim(execution())
            duplicate = api.organization.on_patrol_claim(execution())
            assert duplicate is first
            await api.patrol.started.wait()
            assert len(api.patrol.calls) == 1
            with pytest.raises(PermissionError, match="跨 Agent"):
                api.organization.on_patrol_claim(execution("execution-b", "agent-b"))
        assert first.cancelled()

    asyncio.run(scenario())


def test_acp_session_uses_existing_connection_without_starting_a_model():
    async def scenario():
        api = API()
        connection = object()
        async with PatrolHost(api, turn_lock=asyncio.Lock(), connection=connection,
                               session_id="session-a") as host:
            api.organization.on_patrol_claim(execution())
            await api.patrol.started.wait()
            assert api.patrol.calls[0][0] == "watch_acp"
            assert api.patrol.calls[0][4:] == (connection, "session-a")
            assert host.execution_id == "execution-a"

    asyncio.run(scenario())


def test_watcher_failure_is_recorded_and_propagated_on_normal_exit():
    async def scenario():
        api = API(Patrol(failure=RuntimeError("watch failed")))
        with pytest.raises(RuntimeError, match="watch failed"):
            async with PatrolHost(api, turn_lock=asyncio.Lock(), wake=lambda _: True) as host:
                api.organization.on_patrol_claim(execution())
                await api.patrol.started.wait()
                await yield_until(lambda: host.watch_status == "failed")
                assert isinstance(host.watch_error, RuntimeError)

    asyncio.run(scenario())
