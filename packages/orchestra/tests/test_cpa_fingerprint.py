import asyncio
import json
import sys
import time
from unittest.mock import AsyncMock

import httpx
import pytest
import yaml
from test_cpa_live_recovery import NOW, account, limits, transport

from orchestra.config import GatewayConfig
from orchestra.cpa_fingerprint import ASTRA, GROUP, LUNA, SUB, CpaFingerprintWorker
from orchestra.engine import EngineResult, Gateway
from orchestra.quota.official import (
    OfficialWindow,
    UsageRead,
    fetch_cpa_management_reads,
)
from orchestra.types import Decision, GatewayRequest


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_GW_KEY", "test")
    providers = {}
    for pid, name in [("astra", ASTRA), ("other", ASTRA), ("restricted", LUNA), ("normal", "gpt-6-luna")]:
        providers[pid] = {
            "adapter": "anthropic",
            "base_url": "http://127.0.0.1:1234",
            "api_key_env": "TEST_GW_KEY",
            "cache_domain": pid,
            "quota_key": "shared",
            "billing": "plan",
            "tier": 1,
            "models": {name: {}},
            "usage": {
                "format": "cpa_management",
                "auth_file": str(tmp_path / "key"),
                "window_map": {"primary": "5h"},
            },
            "cliproxy": {"group": GROUP, "accounts": {"p": "a.json", "q": "b.json"}},
        }
    targets = {
        pid: {
            "agent": "claude_code",
            "gateway": "cpa",
            "model": next(iter(providers[pid]["models"])),
            "account": {"mode": "auto", "ref": pid},
            "provider": pid,
        }
        for pid in ("restricted", "normal")
    }
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "providers": providers,
                "execution_targets": targets,
                # 故意逆序，不能靠手排才能优先利用受限账号。
                "model_pools": {SUB: ["normal", "restricted"]},
                "model_aliases": {"smart": ["astra/" + ASTRA]},
                "settings": {
                    "cpa_fingerprint": {
                        "enabled": True,
                        "python": sys.executable,
                        "bank": str(path),
                        "sub_target": "restricted",
                    }
                },
            }
        )
    )
    return GatewayConfig.load(path)


def observe(worker, pct, *, duration=18000, week=0, age=0, complete=True, unavailable=False):
    now = time.time()
    primary = OfficialWindow("primary", "ok", pct, None, now - age, duration)
    secondary = OfficialWindow("secondary", "ok", week, None, now, 604800)
    read = UsageRead(
        now,
        accounts={"p": {"primary": primary, "secondary": secondary}},
        complete_accounts={"p"} if complete else set(),
        unavailable={"p"} if unavailable else set(),
    )
    worker.observe(read, {"p": "a.json"}, now=now, stale_after=60, key="test")


def test_only_one_per_real_5h_recovery(cfg, tmp_path):
    w = CpaFingerprintWorker(cfg, tmp_path)
    w._round = AsyncMock(return_value=ASTRA)

    async def run():
        observe(w, 0)
        observe(w, 0, week=100)
        observe(w, 100, duration=604800)
        observe(w, 0)
        assert w.task is None
        observe(w, 100)
        for bad in [
            {"age": 300},
            {"week": 100},
            {"duration": None},
            {"complete": False},
            {"unavailable": True},
        ]:
            observe(w, 0, **bad)
        assert w.task is None
        observe(w, 2)
        observe(w, 2)
        await w.task
        observe(w, 2)
        assert w._round.await_count == 1
        observe(w, 100)
        observe(w, 0)
        await w.task
        assert w._round.await_count == 2
        assert not w.restricted("p")

    asyncio.run(run())


@pytest.mark.parametrize("result", [None, ValueError(), TimeoutError()])
def test_inconclusive_never_reclassifies(cfg, tmp_path, result):
    w = CpaFingerprintWorker(cfg, tmp_path)
    w._round = AsyncMock(side_effect=[result])

    async def run():
        observe(w, 100)
        observe(w, 0)
        await w.task
        assert not w.restricted("p")
        assert w.rows["p"]["last_probe"] in ("error", "inconclusive")

    asyncio.run(run())


def test_luna_override_preserves_other_slots_and_super(cfg, tmp_path):
    path = tmp_path / 'config.yaml'
    raw = yaml.safe_load(path.read_text())
    raw['execution_targets']['claude'] = {
        'agent': 'claude_code', 'gateway': 'claude-official', 'model': 'claude-opus-5-6',
        'account': {'mode': 'configured', 'ref': 'claude-code'}, 'provider': None,
    }
    raw['model_pools'][SUB].append('claude')
    raw['model_pools']['agentos-superior'] = ['claude', 'normal']
    raw['model_pool_priorities'] = {SUB: {'normal': 20, 'claude': 10}}
    path.write_text(yaml.safe_dump(raw))
    pools = GatewayConfig.load(path).model_pools
    assert pools[SUB] == ('restricted', 'claude', 'normal')
    assert pools['agentos-superior'] == ('claude', 'normal')


def test_luna_priority_follows_classification_without_reloading(cfg, tmp_path):
    from orchestra.dispatch import Dispatch

    async def run():
        gw = Gateway(cfg, tmp_path / 'ledger.db')
        worker = gw.cpa_fingerprint
        worker._round = AsyncMock(side_effect=[LUNA, ASTRA])

        def select(session):
            req = GatewayRequest(model_alias=SUB, session_id=session, protocol='anthropic')
            return gw.router.select(req).provider.id

        try:
            plan = Dispatch(harness='pi', sub_only=True).plan(cfg)
            assert plan['order'] == ['restricted', 'normal']
            assert select('before') == 'normal'
            # 单轮 Astra 不解除已经确认的隔离。
            for session in ('degraded', 'later-astra'):
                observe(worker, 100)
                observe(worker, 1)
                await worker.task
                assert select(session) == 'restricted'
            gw._cpa_reads[(GROUP, LUNA)] = UsageRead(time.time(), disabled={'p'})
            assert select('disabled') == 'normal'
        finally:
            await gw.aclose()

    asyncio.run(run())


def test_routing_persistent_and_scoped(cfg, tmp_path):
    async def run():
        worker = CpaFingerprintWorker(cfg, tmp_path)
        probe = AsyncMock(side_effect=[LUNA, RuntimeError()])
        worker._round = probe
        observe(worker, 100)
        observe(worker, 1)
        await worker.task
        probe.assert_awaited_once_with("p", "test")
        assert worker.rows["p"]["last_probe"] == "degraded"
        assert CpaFingerprintWorker(cfg, tmp_path).restricted("p")
        observe(worker, 100)
        observe(worker, 1)
        await worker.task
        assert probe.await_count == 2 and worker.rows["p"]["last_probe"] == "error"
        assert worker.path.stat().st_mode & 0o777 == 0o600
        assert "a.json" not in worker.path.read_text()
        gw = Gateway(cfg, tmp_path / "ledger.db")
        try:
            assert gw.cpa_fingerprint.restricted("p")
            providers = cfg.providers
            for pid in ("astra", "other", "normal"):
                assert set(
                    gw._cpa_states(providers[pid], next(iter(providers[pid].models)), time.time())
                ) == {"q"}
            assert set(gw._cpa_accounts(providers["astra"])) == {"p", "q"}
            assert not gw._fingerprint_admission(
                providers["restricted"], LUNA, "agentos-superior", time.time()
            )
            req = GatewayRequest(model_alias=SUB, session_id="task", protocol="anthropic")
            decision = gw.router.select(req)
            assert decision.provider.id == "restricted"
            gw._invoke_once = AsyncMock(return_value=EngineResult(status=200))
            await gw._invoke_cpa(decision, "anthropic", {}, req)
            assert gw._invoke_once.await_args.kwargs["wire_model"] == "p/" + LUNA
            await gw._invoke_cpa(Decision(providers["astra"], ASTRA, "test"), "anthropic", {}, req)
            assert gw._invoke_once.await_args.kwargs["wire_model"] == "q/" + ASTRA
            gw._cpa_reads[(GROUP, LUNA)] = UsageRead(time.time(), disabled={"p"})
            assert (
                gw.router.select(
                    GatewayRequest(model_alias=SUB, session_id="new", protocol="anthropic")
                ).provider.id
                == "normal"
            )
        finally:
            await gw.aclose()

    asyncio.run(run())


def test_queue_uses_latest_snapshot(cfg, tmp_path):
    w = CpaFingerprintWorker(cfg, tmp_path)
    calls = []

    def refresh(values, disabled):
        now = time.time()
        accounts = {
            p: {"primary": OfficialWindow("primary", "ok", pct, None, now, 18000)}
            for p, pct in values.items()
        }
        read = UsageRead(now, accounts=accounts, complete_accounts=set(accounts), disabled=disabled)
        w.observe(read, accounts, now=now, stale_after=60, key="test")

    async def probe(prefix, _key):
        calls.append(prefix)
        if prefix == "p":
            refresh({"p": 1, "q": 0, "r": 0}, {"q"})
        return ASTRA

    async def run():
        w._round = probe
        refresh({"p": 100, "q": 100, "r": 100}, set())
        refresh({"p": 0, "q": 0, "r": 100}, set())
        await w.task
        assert calls == ["p", "r"]
        assert w.due(time.time()) == {"q"}

    asyncio.run(run())


def _seed_restricted_state(directory, *, version=2, streak=0, last_probe="degraded"):
    if version == 1:
        accounts = {f"{GROUP}\x1f{ASTRA}\x1fp": {"status": "degraded"}}
    else:
        row = {"restricted": True, "source": "confirmed", "last_probe": last_probe}
        if streak:
            row["astra_streak"] = streak
        accounts = {"p": row}
    (directory / "cpa-fingerprint-state.json").write_text(
        json.dumps({"version": version, "accounts": accounts}), encoding="utf-8"
    )


@pytest.mark.parametrize("version", [1, 2], ids=["legacy", "confirmed"])
def test_two_independent_astra_rounds_clear_restriction_after_restart(cfg, tmp_path, version):
    _seed_restricted_state(tmp_path, version=version, last_probe="astra")
    worker = CpaFingerprintWorker(cfg, tmp_path)
    worker._round = AsyncMock(return_value=ASTRA)

    async def run():
        observe(worker, 100)
        observe(worker, 0)
        await worker.task
        assert worker.restricted("p")
        assert worker.rows["p"]["astra_streak"] == 1
        assert worker.rows["p"]["source"] == ("legacy" if version == 1 else "confirmed")
        saved = json.loads(worker.path.read_text())
        assert saved["accounts"]["p"]["astra_streak"] == 1

        restarted = CpaFingerprintWorker(cfg, tmp_path)
        assert restarted.restricted("p")
        assert restarted.rows["p"]["astra_streak"] == 1
        restarted._round = AsyncMock(return_value=ASTRA)
        observe(restarted, 100)
        observe(restarted, 0)
        await restarted.task
        assert not restarted.restricted("p")
        assert "source" not in restarted.rows["p"]
        assert restarted.rows["p"].get("astra_streak", 0) == 0

    asyncio.run(run())


def test_idle_restricted_rechecks_only_when_due_and_admissible(cfg, tmp_path, monkeypatch):
    _seed_restricted_state(tmp_path)
    worker = CpaFingerprintWorker(cfg, tmp_path)
    worker._round = AsyncMock(side_effect=[ASTRA, ASTRA, LUNA])
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)

    async def run():
        nonlocal now
        assert worker.due(now) == {"p"}
        for bad in [{"week": 100}, {"age": 300}, {"complete": False}, {"unavailable": True}]:
            observe(worker, 10, **bad)
        assert worker.task is None
        observe(worker, 10)
        await worker.task
        assert worker.restricted("p")
        now += 17999
        assert not worker.due(now)
        observe(worker, 10)
        assert not worker.pending and worker.task.done()
        now += 1
        assert worker.due(now) == {"p"}
        observe(worker, 10)
        await worker.task
        assert not CpaFingerprintWorker(cfg, tmp_path).restricted("p")
        now += 18000
        assert not worker.due(now)
        observe(worker, 100)
        now += 1
        observe(worker, 0)
        await worker.task
        assert worker.restricted("p")
        assert worker._round.await_count == 3

    asyncio.run(run())


@pytest.mark.parametrize("bad", [None, ValueError(), LUNA], ids=["inconclusive", "error", "luna"])
def test_non_astra_result_breaks_astra_streak(cfg, tmp_path, bad):
    _seed_restricted_state(tmp_path, streak=0)
    worker = CpaFingerprintWorker(cfg, tmp_path)
    worker._round = AsyncMock(side_effect=[ASTRA, bad])

    async def run():
        observe(worker, 100)
        observe(worker, 0)
        await worker.task
        assert worker.rows["p"]["astra_streak"] == 1
        assert worker.restricted("p")

        observe(worker, 100)
        observe(worker, 0)
        await worker.task
        assert worker.restricted("p")
        assert worker.rows["p"].get("astra_streak", 0) == 0

    asyncio.run(run())


def test_interrupted_probe_breaks_astra_streak(cfg, tmp_path):
    _seed_restricted_state(tmp_path, streak=1, last_probe="astra")
    worker = CpaFingerprintWorker(cfg, tmp_path)
    started = asyncio.Event()

    async def interrupted(_prefix, _key):
        started.set()
        await asyncio.Future()

    worker._round = interrupted

    async def run():
        observe(worker, 100)
        observe(worker, 0)
        await started.wait()
        await worker.close()
        row = json.loads(worker.path.read_text())["accounts"]["p"]
        assert row["restricted"]
        assert row.get("astra_streak", 0) == 0
        assert row["last_probe"] == "interrupted"
        assert not CpaFingerprintWorker(cfg, tmp_path).due(time.time())

    asyncio.run(run())


def test_second_astra_switches_routing_out_of_restricted_pool(cfg, tmp_path):
    _seed_restricted_state(tmp_path, streak=1, last_probe="astra")

    async def run():
        gw = Gateway(cfg, tmp_path / "ledger.db")
        worker = gw.cpa_fingerprint
        worker._round = AsyncMock(return_value=ASTRA)
        request = GatewayRequest(model_alias=SUB, session_id="streak", protocol="anthropic")
        try:
            assert gw.router.select(request).provider.id == "restricted"
            observe(worker, 100)
            observe(worker, 0)
            await worker.task
            assert not worker.restricted("p")
            assert gw.router.select(request).provider.id == "normal"
            assert "p" in gw._cpa_accounts(cfg.providers["astra"], ASTRA)
            assert "p" not in gw._cpa_accounts(cfg.providers["restricted"], LUNA)
        finally:
            await gw.aclose()

    asyncio.run(run())


def test_due_account_refreshes_once_not_from_synthetic_reset():
    item = account()
    item["name"] = "a.json"
    item["quota"] = {
        "observed_at": NOW - 10,
        "signals": {
            "X-Codex-Primary-Used-Percent": 100,
            "X-Codex-Primary-Window-Minutes": 300,
            "X-Codex-Primary-Reset-At": NOW - 1,
            "X-Codex-Secondary-Used-Percent": 40,
            "X-Codex-Secondary-Window-Minutes": 10080,
        },
    }
    body = limits()
    body["rate_limit"]["primary_window"]["limit_window_seconds"] = 18000
    other = account("b")
    other["name"] = "b.json"
    other["quota"] = {
        "observed_at": NOW - 5,
        "signals": {
            "X-Codex-Primary-Used-Percent": 5,
            "X-Codex-Primary-Window-Minutes": 300,
            "X-Codex-Secondary-Window-Minutes": 0,
        },
    }
    mock, calls = transport(payload=body, files=[other, item])

    async def run():
        async with httpx.AsyncClient(transport=mock) as client:
            for due in (set(), {"p"}):
                reads = await fetch_cpa_management_reads(
                    client,
                    models=(ASTRA, LUNA),
                    accounts={"p": "a.json", "q": "b.json"},
                    recovery_due=due,
                    base_url="http://cpa.test",
                    api_key="management-test",
                    now=NOW,
                )
                window = reads[ASTRA].accounts["p"]["primary"]
                assert window.duration_s == (18000 if due else None)
                assert reads[LUNA].accounts["q"]["primary"].observed_at == NOW - 5
                assert reads[ASTRA].windows["primary"].percent == 5
        assert [req.method for req in calls].count("POST") == 1

    asyncio.run(run())
