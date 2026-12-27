"""Patrol policy regression tests against a real temporary SQLite Platform."""
from __future__ import annotations

import json
import time

from praxismesh.patrol_policy import decide
from praxismesh.sdk import Platform


def _scope(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    platform = Platform(tmp_path / "state")
    workspace = platform.workspaces.attach(root)
    organization = platform.organization.create("patrol", workspace_id=workspace.id)
    planner_role = platform.organization.create_role(organization.id, "planner")
    member_role = platform.organization.create_role(organization.id, "member")
    planner_agent = platform.organization.register(organization.id, workspace.id, "manual")
    member_agent = platform.organization.register(organization.id, workspace.id, "manual", capabilities=['headed-super'])
    planner_lease = platform.organization.acquire(planner_agent.id, planner_role.id)
    member_lease = platform.organization.acquire(member_agent.id, member_role.id)
    planner = platform.organization.create_task(planner_role.id, workspace.id, "总任务", ("交付",))
    member = platform.organization.create_task(member_role.id, workspace.id, "成员任务", ("交付",))
    return platform, planner, member, planner_lease, member_lease


def test_progress_recovery_and_normal_running_is_stable(tmp_path):
    platform, planner, member, planner_lease, member_lease = _scope(tmp_path)
    try:
        planner_execution = platform.organization.claim(planner_lease.id, planner_lease.token, planner.id)
        member_execution = platform.organization.claim(member_lease.id, member_lease.token, member.id)
        platform.organization.checkpoint(member_execution.id, member_lease.token, {
            "private_checkpoint": "must-not-leak", "completed_steps": ["must-not-leak"], "pending_actions": []
        })
        now = time.time()
        first = decide(platform.store.connection, planner.id, [planner.id, member.id],
                       now=now, stale_after=3600)
        second = decide(platform.store.connection, planner.id, [planner.id, member.id],
                        now=now, stale_after=3600)
        assert first == second
        assert first[planner.id]["progress"] == {"completed": 0, "total": 1, "completion_rate": 0.0}
        assert first[planner.id]['priority'] == 'normal'
        assert first[planner.id]['action'] == 'review_progress'
        assert first[planner.id]['status_counts'] == {'running': 1}
        assert first[planner.id]['members'][0]['task_id'] == member.id
        assert first[planner.id]['members'][0]['execution_id'] == member_execution.id
        assert first[planner.id]['members'][0]['checkpoint_counts'] == {'completed_steps': 1, 'pending_actions': 0}
        assert "private_checkpoint" not in json.dumps(first, ensure_ascii=False)
        assert "must-not-leak" not in json.dumps(first, ensure_ascii=False)
        assert "activity_at" not in json.dumps(first, ensure_ascii=False)
        assert member.id not in first  # ordinary running is silent

        # A checkpoint heartbeat changes activity time, not the stable patrol payload.
        platform.organization.checkpoint(member_execution.id, member_lease.token, {
            "private_checkpoint": "must-not-leak", "completed_steps": ["must-not-leak"], "pending_actions": []
        })
        after_checkpoint = decide(platform.store.connection, planner.id, [planner.id, member.id],
                                  now=time.time(), stale_after=3600)
        assert after_checkpoint == first

        # A new claim sees the prior checkpoint, but patrol still emits only stable status facts.
        platform.organization.release(member_lease.id, member_lease.token)
        recovered_lease = platform.organization.acquire(member_lease.agent_id, member_lease.role_id)
        recovered = platform.organization.claim(recovered_lease.id, recovered_lease.token, member.id)
        assert recovered.checkpoint["private_checkpoint"] == "must-not-leak"
        after_recovery = decide(platform.store.connection, planner.id, [planner.id, member.id],
                                now=time.time(), stale_after=3600)
        assert member.id not in after_recovery
        assert planner_execution.id != recovered.id
    finally:
        platform.close()


def test_timeout_dependency_and_side_task_privacy(tmp_path):
    platform, planner, member, planner_lease, member_lease = _scope(tmp_path)
    try:
        platform.organization.claim(planner_lease.id, planner_lease.token, planner.id)
        member_execution = platform.organization.claim(member_lease.id, member_lease.token, member.id)
        # Keep the Agent heartbeat current so the diagnosis is execution inactivity, not a leaked timestamp.
        with platform.store.transaction() as db:
            db.execute("UPDATE tasks SET updated_at=1 WHERE id=?", (member.id,))
            db.execute("UPDATE executions SET updated_at=1 WHERE id=?", (member_execution.id,))
            db.execute("UPDATE agents SET heartbeat_at=? WHERE id=?", (time.time(), member_lease.agent_id))
        timed = decide(platform.store.connection, planner.id, [planner.id, member.id],
                       now=100, stale_after=10)
        assert timed[member.id]["kind"] == "stalled"
        assert timed[member.id]["priority"] == "attention"
        assert timed[member.id]["action"] == "review_progress"
        assert timed[member.id]["execution_id"] == member_execution.id
        assert timed[planner.id]["priority"] == "attention"
        assert timed[planner.id]["action"] == "review_progress"

        # A side task is not in the supplied scope and cannot influence or appear in the result.
        side = platform.organization.create_task(member_lease.role_id, member.workspace_id,
                                                 "SIDE_SECRET_GOAL", ("交付",), context="SIDE_SECRET_CONTEXT")
        scoped = decide(platform.store.connection, planner.id, [planner.id, member.id],
                        now=100, stale_after=10)
        encoded = json.dumps(scoped, ensure_ascii=False)
        assert side.id not in encoded
        assert "SIDE_SECRET" not in encoded
        assert "activity_at" not in encoded

        # Dependency state is scoped and actionable, without copying its public summary or goal.
        source = platform.organization.create_task(member_lease.role_id, member.workspace_id,
                                                   "source", ("交付",))
        dependent = platform.organization.create_task(member_lease.role_id, member.workspace_id,
                                                      "dependent", ("交付",), dependencies=(source.id,))
        dependency_result = decide(platform.store.connection, planner.id,
                                   [planner.id, source.id, dependent.id], now=time.time(), stale_after=3600)
        assert dependent.id not in dependency_result  # 未认领的任务没有收件宿主
        assert dependency_result[planner.id]['issues'] == [
            {'kind': 'dependency_blocked', 'task_id': dependent.id, 'dependency_ids': [source.id]}]
        platform.organization.finish(member_execution.id, member_lease.token, 'done', {'交付': 'checked'})
        current = platform.organization.claim(member_lease.id, member_lease.token, source.id)
        platform.organization.finish(current.id, member_lease.token, 'done', {'交付': 'checked'})
        dependent_execution = platform.organization.claim(member_lease.id, member_lease.token, dependent.id)
        ready = decide(platform.store.connection, planner.id, [source.id, dependent.id], now=time.time(), stale_after=3600)
        assert ready[dependent.id]['kind'] == 'dependency_ready'
        assert ready[dependent.id]['priority'] == 'normal'
        assert ready[dependent.id]['action'] == 'verify_dependency'
        assert ready[dependent.id]['execution_id'] == dependent_execution.id
        assert ready[dependent.id]['dependency_ids'] == [source.id]
    finally:
        platform.close()
