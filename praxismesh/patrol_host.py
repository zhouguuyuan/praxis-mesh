"""绑定有头宿主的在线会话；不创建进程或伪造无头执行的存活心跳。"""
from __future__ import annotations

import asyncio

from .patrol_policy import HEADED_SUPER

_RENEW_SECONDS = 20


class PatrolHost:
    """一条有头会话独占一个 Platform；认领提交后跟随该 Agent 的当前执行。"""

    def __init__(self, api, *, turn_lock, wake=None, connection=None, session_id=None):
        if connection is None:
            if not callable(wake) or session_id is not None:
                raise ValueError('需要异步 wake 或已有 ACP connection 和 session_id')
        elif wake is not None or not session_id:
            raise ValueError('ACP 需提供 session_id，不能同时传 wake')
        self.api = api
        self.turn_lock = turn_lock
        self.wake = wake
        self.connection = connection
        self.session_id = session_id
        self.agent_id = self.execution_id = None
        self.watch_task = self.watch_error = None
        self.watch_status = 'idle'
        self._callback = self._claim

    async def __aenter__(self):
        org = self.api.organization
        if org.on_patrol_claim is not None:
            raise RuntimeError('此 Platform 已绑定有头会话')
        self._loop = asyncio.get_running_loop()
        org.on_patrol_claim = self._callback
        return self

    async def __aexit__(self, exc_type, exc, tb):
        org = self.api.organization
        if org.on_patrol_claim is self._callback:
            org.on_patrol_claim = None
        if self.watch_task:
            self.watch_task.cancel()
            await asyncio.gather(self.watch_task, return_exceptions=True)
            if exc_type is None and self.watch_error:
                raise self.watch_error

    def _claim(self, execution):
        if asyncio.get_running_loop() is not self._loop:
            raise RuntimeError('请在宿主会话事件循环内认领')
        if self.agent_id and self.agent_id != execution.agent_id:
            raise PermissionError('有头会话不能跨 Agent 唤醒')
        if self.execution_id == execution.id:
            return self.watch_task
        if HEADED_SUPER not in self.api.organization.get_agent(execution.agent_id).capabilities:
            raise PermissionError('仅有头 Super 可接收巡检')
        if self.watch_task and not self.watch_task.done():
            # 同一 Agent 只有在旧执行已终结时才可能重新认领。
            self.watch_task.cancel()
        self.agent_id, self.execution_id = execution.agent_id, execution.id
        self.watch_status, self.watch_error = 'running', None
        self.watch_task = self._loop.create_task(self._watch(execution), name='praxismesh-patrol-watch')
        self.watch_task.add_done_callback(self._done)
        return self.watch_task

    def _done(self, task):
        error = None if task.cancelled() else task.exception()
        if task is self.watch_task:
            self.watch_error = error
            self.watch_status = 'failed' if error else 'stopped'

    async def _renew(self, execution):
        org = self.api.organization
        while True:
            await asyncio.sleep(_RENEW_SECONDS)
            current = org._execution(execution.id, execution.token)
            if current.run_id is not None:
                raise PermissionError('已绑定无头 Run，停止有头监听')
            appointment = org.get_appointment(current.appointment_id)
            if appointment.expires_at - org.clock() <= 40:
                org.heartbeat(appointment.id, execution.token)

    async def _watch(self, execution):
        patrol = self.api.patrol
        args = (execution.id, execution.token)
        if self.connection is None:
            listen = patrol.watch(*args, turn_lock=self.turn_lock, wake=self.wake)
        else:
            listen = patrol.watch_acp(*args, turn_lock=self.turn_lock, connection=self.connection,
                                     session_id=self.session_id)
        tasks = [asyncio.create_task(listen), asyncio.create_task(self._renew(execution))]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except PermissionError:
            if self.api.organization.get_execution(execution.id).status not in {'done', 'failed', 'cancelled', 'blocked'}:
                raise
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
