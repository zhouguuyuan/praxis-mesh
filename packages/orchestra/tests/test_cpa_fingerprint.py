import asyncio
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
                "model_pools": {SUB: ["restricted", "normal"]},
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
