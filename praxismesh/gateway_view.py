"""Bounded read-only projection of an explicitly selected local gateway without importing configuration or credentials."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import math
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

SCHEMA = "praxismesh.gateway-view/1"
_LIMIT = 1024 * 1024


def validate_gateway_url(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or any(character.isspace() for character in value):
        raise ValueError("gateway-url must be a local HTTP(S) address without whitespace")
    try:
        parsed = urlsplit(value)
        port = parsed.port
        valid = (parsed.scheme in {"http", "https"}
                 and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
                 and parsed.username is None and parsed.password is None
                 and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment
                 and (port is None or 1 <= port <= 65535))
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError("gateway-url must be a local HTTP(S) address without credentials, query or subpaths")
    return value.rstrip("/")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get(base: str, path: str) -> dict:
    # Local services bypass environment proxies; send no platform Bearer/cookies and follow no redirects.
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    req = Request(base + path, headers={"Accept": "application/json", "User-Agent": "local-readonly-client"})
    with opener.open(req, timeout=1.5) as response:
        raw = response.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError("Gateway response exceeds 1 MiB")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Gateway response is not a JSON object")
    return data


def _text(value, fallback=""):
    return value[:200] if isinstance(value, str) else fallback


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def _boolean(value):
    return value if type(value) is bool else None


def _rows(value, *, tail=False):
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError("Gateway response lacks an expected list; inspect the gateway version")
    return value[-200:] if tail else value[:200]


def _health(data):
    stats = data.get("stats")
    if not isinstance(stats, dict) or not isinstance(stats.get("by_provider"), dict):
        raise ValueError("Gateway response lacks runtime statistics; inspect the gateway version")
    active = [{key: _text(row.get(key)) for key in ("alias", "provider", "model", "phase")}
              | {"elapsed_s": _number(row.get("elapsed_s"))} for row in _rows(stats.get("active"))]
    recent = [{key: _text(row.get(key)) for key in ("alias", "provider", "model", "error_class")}
              | {key: _number(row.get(key)) for key in ("ts", "status", "latency_s")}
              for row in _rows(stats.get("recent"), tail=True)[-10:]]
    usage = []
    for provider, row in list(stats["by_provider"].items())[:200]:
        if not isinstance(row, dict):
            continue
        unknown_only = row.get("usage_known_requests") == 0 and (_number(row.get("usage_unknown_requests")) or 0) > 0
        usage.append({"provider": _text(provider), "requests": _number(row.get("requests")),
                      "errors": _number(row.get("errors")), "usage_complete": _boolean(row.get("usage_complete"))}
                     | {key: None if unknown_only else _number(row.get(key))
                        for key in ("input_tokens", "output_tokens", "cache_read_tokens")})
    return {"active": active, "recent": recent, "usage": usage}


def _models(data):
    running = data.get("running")
    if not isinstance(running, dict):
        raise ValueError("Gateway response lacks runtime model snapshots; inspect the gateway version")
    providers = [{"id": _text(row.get("id")),
                  "models": [_text(model) for model in row.get("models", [])[:200] if isinstance(model, str)]}
                 for row in _rows(running.get("providers"))]
    targets = {row.get("id"): {"id": _text(row.get("id")), "model": _text(row.get("model")),
                               "provider": _text(row.get("provider")) or None,
                               "agent": _text(row.get("agent")) or None}
               for row in _rows(running.get("execution_targets", [])) if isinstance(row.get("id"), str)}
    raw_pools = running.get("model_pools", {})
    if not isinstance(raw_pools, dict):
        raise ValueError("Invalid gateway model-pool schema")
    pools = [{"id": _text(name), "targets": [targets.get(target, {"id": _text(target), "model": "",
                                                                "provider": None, "agent": None})
                                            for target in members[:200] if isinstance(target, str)]}
             for name, members in list(raw_pools.items())[:200] if isinstance(members, list)]
    return {"providers": providers, "pools": pools}


def _quota(data):
    providers = data.get("providers")
    if not isinstance(providers, dict):
        raise ValueError("Gateway response lacks quota provenance; inspect the gateway version")
    result = []
    for provider, row in list(providers.items())[:200]:
        if not isinstance(row, dict):
            continue
        metered = _boolean(row.get("metered"))
        windows = []
        for window in _rows(row.get("windows", [])):
            source, stale = _text(window.get("source")), _boolean(window.get("stale"))
            known = metered is True and stale is False and source in {"official_api", "local_ledger"}
            percent = _number(window.get("official_percent")) if known and source == "official_api" else None
            if percent is not None and percent > 100:
                percent = None
            windows.append({"window": _text(window.get("window")), "source": source, "stale": stale,
                            "official_percent": percent,
                            "reset_in_s": _number(window.get("reset_in_s")),
                            "fetched_age_s": _number(window.get("fetched_age_s"))}
                           | {key: _number(window.get(key)) if known else None for key in ("used", "limit", "remaining")})
        result.append({"id": _text(provider), "billing": _text(row.get("billing")),
                       "metered": metered, "windows": windows})
    return {"providers": result}


def _section(base, path, transform, empty):
    try:
        return {"status": "ok", "error": None} | transform(_get(base, path))
    except HTTPError as exc:
        error = f"Gateway read failed: HTTP {exc.code}"
    except (URLError, TimeoutError, OSError):
        error = "Cannot connect to local gateway or read timed out; inspect service/startup arguments"
    except (ValueError, TypeError, KeyError):
        error = "Gateway response schema is incompatible or oversized; inspect the gateway version"
    return {"status": "error", "error": error} | empty


def snapshot(url: str | None) -> dict:
    base = validate_gateway_url(url)
    sections = {"health": ("/admin/health", _health, {"active": [], "recent": [], "usage": []}),
                "models": ("/admin/model-config", _models, {"providers": [], "pools": []}),
                "quota": ("/admin/quota", _quota, {"providers": []})}
    result = {"schema": SCHEMA, "configured": base is not None, "url": base,
              "sampled_at": time.time(), "status": "disabled"}
    if base is None:
        return result | {name: {"status": "error", "error": "Gateway connection is unconfigured"} | empty
                         for name, (_, _, empty) in sections.items()}
    # Sample three fixed read-only endpoints independently; one failure must not turn other sources into apparently empty data.
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {name: pool.submit(_section, base, path, transform, empty)
                   for name, (path, transform, empty) in sections.items()}
        result |= {name: future.result() for name, future in futures.items()}
    successes = sum(result[name]["status"] == "ok" for name in sections)
    result["status"] = "online" if successes == 3 else "partial" if successes else "unreachable"
    return result
