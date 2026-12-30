"""在 Orchestra 的额度刷新后按账号检测；指纹分类不修改共享额度或 CPA 凭据。"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

ASTRA = "gpt-6.3-astra"
LUNA = "gpt-5.6-luna"
SUB = "agentos-subordinate"
GROUP = "codex"
PRIMARY_WINDOW_S = 5 * 3600
PREFIX = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
log = logging.getLogger(__name__)


def _detect():
    """独立解释器入口：只向指定 prefix 请求 Astra，不重试或回退到 Luna。"""
    import lmfpd

    request = json.load(sys.stdin)
    detector = lmfpd.load(source=[], cache=request["bank"], ttl=math.inf)
    result = detector.detect(
        base_url=request["url"],
        api_key=request["key"],
        model=f"{request['prefix']}/{ASTRA}",
        api="responses",
        stream=True,
        count=3,
        parallel=3,
        timeout=300,
    )
    samples = result["samples"]
    analysis = result.get("analysis") or {}
    if (
        len(samples) != 3
        or not analysis
        or (result.get("error") and analysis.get("decision") == "scored")
        or any(s["state"] not in ("complete", "truncated") or s.get("error") for s in samples)
    ):
        raise ValueError("指纹样本不足")
    if analysis.get("decision") != "scored":
        print("[null, null]")
        return
    print(json.dumps([analysis["prediction"], analysis["probability"]], allow_nan=False))


class CpaFingerprintWorker:
    def __init__(self, cfg, directory: Path):
        raw = cfg.settings.get("cpa_fingerprint", {})
        if not isinstance(raw, dict) or type(raw.get("enabled", False)) is not bool:
            raise ValueError("cpa_fingerprint.enabled 必须为布尔值")
        self.enabled = raw.get("enabled", False)
        self.path = directory / "cpa-fingerprint-state.json"
        self.rows = {}
        self.task = None
        self.pending = {}
        self.aliases = set()
        if not self.enabled:
            return
        self.python = Path(raw["python"]).expanduser()
        legacy = "script" in raw and "sub_target" not in raw
        self.bank = (
            Path(raw["script"]).with_name("lmfpd-data.bin") if legacy else Path(raw["bank"])
        ).expanduser()
        if not all(p.is_absolute() and p.is_file() for p in (self.python, self.bank)):
            raise ValueError("请检查指纹解释器和本地指纹库绝对路径")
        # 旧配置没有专用目标时只隔离，不把受限账号错送给 6 Luna。
        self.provider = None
        if not legacy:
            target = cfg.execution_targets[raw["sub_target"]]
            if (
                target.id not in cfg.model_pools.get(SUB, ())
                or target.model != LUNA
                or not target.alias
                or target.id in cfg.model_pools.get("agentos-superior", ())
            ):
                raise ValueError("指纹专用目标必须属于 Sub 且仅请求 5.6 Luna")
            self.aliases = {SUB, target.alias}
            self.provider = target.provider
        self.source = next(
            s
            for s in cfg.providers.values()
            if s.cliproxy and s.cliproxy.group == GROUP and ASTRA in s.models
        )
        spec = cfg.providers[self.provider] if self.provider else self.source
        group = [s for s in cfg.providers.values() if s.cliproxy and s.cliproxy.group == GROUP]
        url = urlsplit(spec.base_url)
        if (
            spec not in group
            or url.hostname != "127.0.0.1"
            or url.scheme != "http"
            or url.username is not None
            or url.path not in ("", "/")
            or url.query
            or url.fragment
            or not any(ASTRA in s.models for s in group)
            or any(
                s.billing != "plan"
                or s.base_url != spec.base_url
                or s.api_key_env != spec.api_key_env
                or s.ledger_key != spec.ledger_key
                or not s.usage
                or s.usage.format != "cpa_management"
                for s in group
            )
        ):
            raise ValueError("指纹仅支持同一本地 CPA Codex 套餐组")
        self.url = spec.base_url.rstrip("/") + "/v1"
        self.threshold = cfg.control.admit_max_percent
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data["version"] == 1:
                # 旧版把周窗也记为耗尽。只继承已确认的限制，不继承触发边沿和手填时间。
                for key, row in data["accounts"].items():
                    group, model, prefix = key.split("\x1f")
                    if group == GROUP and model == ASTRA and row.get("status") == "degraded":
                        self.rows[prefix] = {"restricted": True, "source": "legacy"}
            elif data["version"] == 2:
                self.rows = data["accounts"]
            else:
                raise ValueError("未知指纹状态版本")
            for prefix, row in self.rows.items():
                if not PREFIX.fullmatch(prefix) or type(row.get("restricted", False)) is not bool:
                    raise ValueError("指纹状态损坏，请恢复备份")

    def restricted(self, prefix):
        return self.rows.get(prefix, {}).get("restricted", False)

    def _save(self):
        with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as f:
            try:
                json.dump({"version": 2, "accounts": self.rows}, f, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
                os.replace(f.name, self.path)
            finally:
                Path(f.name).unlink(missing_ok=True)

    @staticmethod
    def _due(row, now):
        if row.get("exhausted"):
            return (row.get("reset") or 0) <= now
        # 隔离账号可能一直用不完额度。领取时间先落盘，中断或重启不重复探测。
        last = row.get("started_at") or row.get("finished_at") or 0
        return row.get("restricted", False) and now >= last + PRIMARY_WINDOW_S

    def due(self, now):
        return {p for p, row in self.rows.items() if self._due(row, now)}

    def delay(self, interval):
        now = time.time()
        resets = [
            r["reset"] - now
            for r in self.rows.values()
            if r.get("exhausted") and (r.get("reset") or 0) > now
        ]
        return max(30, min([interval, *resets]))

    def observe(self, read, accounts, *, now, stale_after, key):
        """只消费带有真实 300 分钟时长的官方读数；不从过期时间推断已恢复。"""
        if not self.enabled or read is None:
            return
        # 最新的整轮读数取代排队快照：撤回已不可用的账号，也接纳检测期间刚恢复的账号。
        self.pending.clear()
        for prefix in accounts:
            if prefix in read.disabled or prefix in read.unavailable:
                continue
            windows = read.accounts.get(prefix, {})
            w = windows.get("primary")
            if (
                not w
                or w.duration_s != PRIMARY_WINDOW_S
                or w.status != "ok"
                or not w.observed_at
                or not 0 <= now - w.observed_at <= stale_after
            ):
                continue
            row = self.rows.setdefault(prefix, {})
            if w.observed_at < row.get("observed_at", 0):
                continue
            if w.percent == 100:
                if w.reset_at and w.reset_at <= now:
                    continue
                row.update(exhausted=True, observed_at=w.observed_at, reset=w.reset_at)
                continue
            if (
                w.percent >= self.threshold
                or prefix not in read.complete_accounts
                or any(x.percent >= self.threshold for x in windows.values())
                or w.observed_at < (row.get("reset") or 0)
            ):
                continue
            if key and self._due(row, w.observed_at) and (
                not row.get("exhausted") or w.observed_at > row["observed_at"]
            ):
                self.pending[prefix] = w.observed_at
            if not row.get("exhausted"):
                row.update(exhausted=False, observed_at=w.observed_at)
        self._save()
        if self.pending and (self.task is None or self.task.done()):
            self.task = asyncio.create_task(self._drain(key, stale_after))

    async def _drain(self, key, stale_after):
        try:
            while self.pending:
                prefix = min(self.pending)
                observed = self.pending.pop(prefix)
                row = self.rows[prefix]
                if time.time() - observed > stale_after:
                    continue
                # 先持久化本周期的领取，重启时不重复消费。未领取的账号仍保持待检测。
                first_pass = row.pop("astra_streak", 0) == 1 and row.get("last_probe") == "astra"
                row.update(
                    exhausted=False, reset=None, observed_at=observed,
                    started_at=time.time(), last_probe="interrupted",
                )
                self._save()
                try:
                    prediction = await self._round(prefix, key)
                    if prediction == LUNA:
                        row.update(restricted=True, source="confirmed", last_probe="degraded")
                    elif prediction == ASTRA:
                        row["last_probe"] = "astra"
                        if first_pass:
                            row["restricted"] = False
                            row.pop("source", None)
                        elif row.get("restricted"):
                            row["astra_streak"] = 1
                    else:
                        row["last_probe"] = "inconclusive"
                except (OSError, RuntimeError, ValueError, TypeError) as exc:
                    row["last_probe"] = "error"
                    log.warning("指纹检测失败，保留原路由限制：%s", type(exc).__name__)
                row["finished_at"] = time.time()
                self._save()
        except (OSError, ValueError) as exc:
            log.error("指纹状态保存失败，队列停止：%s", type(exc).__name__)

    async def _round(self, prefix, key):
        if not PREFIX.fullmatch(prefix):
            raise ValueError("非法账号前缀")
        proc = await asyncio.create_subprocess_exec(
            str(self.python),
            "-I",
            __file__,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={"NO_PROXY": "127.0.0.1", "OPENBLAS_NUM_THREADS": "1"},
        )
        payload = json.dumps(
            {"prefix": prefix, "key": key, "bank": str(self.bank), "url": self.url}
        ).encode()
        try:
            output, _ = await asyncio.wait_for(proc.communicate(payload), 330)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode:
            raise RuntimeError("探针未取得三份有效样本")
        prediction, probability = json.loads(output)
        if prediction in (ASTRA, LUNA) and type(probability) in (int, float) and 0.95 <= probability <= 1:
            return prediction
        return None

    async def close(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def snapshot(self):
        return {
            "enabled": self.enabled,
            "running": bool(self.task and not self.task.done()),
            "accounts": self.rows,
        }


if __name__ == "__main__":
    _detect()
