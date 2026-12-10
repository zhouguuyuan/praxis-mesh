"""真实官方客户端的原生子Agent→完整池→SeatMux工具验收。

父模型使用本地确定性假上游，子Agent请求转发隔离候选网关；不消耗Super推理额度。
保留宿主CLAUDECODE与权限上下文，不停用嵌套保护，不修改settings或生产服务。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TASK = ("请使用Read读取input.txt，用Write将实际内容逐字写入output.txt，必须保留末尾换行，"
        "然后Read output.txt核验。所有文件在当前项目目录；最后说明完成情况。")


def check(output: Path, *, candidate_sha: str, code_sha: str, search=False) -> None:
    receipt = json.loads(output.read_text())
    if not candidate_sha or not code_sha or receipt.get("candidate_sha256") != candidate_sha or receipt.get("code_sha256") != code_sha:
        raise ValueError("原生闭环证据与当前配置/代码不匹配")
    (_check_search_result if search else _check_result)(receipt)


def _check_search_result(receipt: dict) -> None:
    searches = [row for row in receipt.get("requests", []) if "web_search_20250305" in row.get("tool_types", [])]
    if not (receipt.get("scope") == "native-client-search" and receipt.get("status") == "success"
            and receipt.get("exit_code") == 0 and receipt.get("subtype") == "success"
            and receipt.get("is_error") is False and receipt.get("permission_denials") == []
            and receipt.get("client_received_sources") is True and searches
            and all(row.get("status") == 200 and row.get("provider") == "seatmux"
                    and row.get("account") and row.get("target") == "canonical-native:hydrogen4"
                    and row.get("search_urls") and row.get("server_search_pair") is True
                    and not row.get("error") and not row.get("stream_errors") for row in searches)):
        raise ValueError("真实客户端 WebSearch、服务端搜索结果或来源消费验收未通过")


def _check_result(receipt: dict) -> None:
    children = [row for row in receipt.get("requests", []) if row.get("model") == "agentos-subordinate"]
    if not (receipt.get("scope") == "native-client-seatmux" and receipt.get("status") == "success"
            and receipt.get("exit_code") == 0 and receipt.get("subtype") == "success"
            and receipt.get("is_error") is False and receipt.get("permission_denials") == []
            and receipt.get("file_exact_match") is True and len(children) >= 3
            and all(row.get("status") == 200 and row.get("provider") == "seatmux"
                    and row.get("account") and row.get("target") == "canonical-native:hydrogen4"
                    and not row.get("error") for row in children)):
        raise ValueError("原生客户端、SeatMux路由、权限或逐字文件验收未通过")


def run(config: Path, output: Path, gateway_url: str | None = None, *, candidate_sha=None, code_sha=None, search=False):
    if gateway_url is not None:
        from urllib.parse import urlsplit
        endpoint = urlsplit(gateway_url)
        if (endpoint.scheme != "http" or endpoint.hostname not in {"127.0.0.1", "localhost"}
                or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment
                or endpoint.path not in {"", "/"}):
            raise ValueError("验收只接受本地 loopback HTTP 网关")
        gateway_url = gateway_url.rstrip("/")
    cli = shutil.which("claude")
    if not cli:
        raise RuntimeError("需要已安装的官方claude客户端")
    records = []
    with tempfile.TemporaryDirectory(prefix="native-sub-accept-") as temp:
        workspace = Path(temp)
        (workspace / "input.txt").write_text("native-seatmux-roundtrip-73\n")
        gateway = log = None
        if gateway_url is None:
            listener = socket.socket()
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            gateway_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
            log = (workspace / "gateway.log").open("w")
            gateway = subprocess.Popen([sys.executable, "-m", "llm_gateway.cli", "serve", "--config", str(config),
                "--ledger", str(workspace / "ledger.db"), "--fd", str(listener.fileno())],
                cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log, pass_fds=(listener.fileno(),))
            listener.close()

        client_sources = []

        class Proxy(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if body.get("model") == "agentos-superior" and "count_tokens" not in self.path:
                    result_seen = any(isinstance(m.get("content"), list) and any(
                        b.get("type") == "tool_result" for b in m["content"] if isinstance(b, dict))
                        for m in body.get("messages", []))
                    content = {"type": "text", "text": "子任务已返回。"} if result_seen else {
                        "type": "tool_use", "id": "toolu_parent_dispatch", "name": "Agent", "input": {
                            "description": "验证SeatMux真实文件工具", "subagent_type": "seatmux-worker", "prompt": TASK}}
                    if search:
                        if result_seen:
                            client_sources.extend(b for m in body.get("messages", []) if isinstance(m.get("content"), list)
                                for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result")
                        else:
                            content = {"type": "tool_use", "id": "toolu_parent_search", "name": "WebSearch",
                                "input": {"query": "Anthropic web search tool official documentation"}}
                    payload = {"id": "msg_local_parent", "type": "message", "role": "assistant", "model": "agentos-superior",
                        "content": [content], "stop_reason": "end_turn" if result_seen else "tool_use",
                        "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
                    if not body.get("stream"):
                        data = json.dumps(payload).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(data)
                        return
                    events = [{"type": "message_start", "message": {**payload, "content": [], "stop_reason": None}},
                        {"type": "content_block_start", "index": 0, "content_block": {
                            **content, "input": {}} if not result_seen else {"type": "text", "text": ""}},
                        {"type": "content_block_delta", "index": 0, "delta": {
                            "type": "text_delta", "text": content["text"]} if result_seen else {
                            "type": "input_json_delta", "partial_json": json.dumps(content["input"], ensure_ascii=False)}},
                        {"type": "content_block_stop", "index": 0},
                        {"type": "message_delta", "delta": {"stop_reason": payload["stop_reason"], "stop_sequence": None},
                         "usage": {"output_tokens": 1}}, {"type": "message_stop"}]
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for event in events:
                        self.wfile.write((f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n").encode())
                        self.wfile.flush()
                    return
                from llm_gateway.core.sessions import derive
                row = {"model": body.get("model"), "status": None, "provider": None, "account": None,
                       "session_key": derive(body, "anthropic"),
                       "tool_names": [tool.get("name") for tool in body.get("tools", [])],
                       "tool_types": [tool.get("type") for tool in body.get("tools", [])],
                       "message_shapes": [{"role": message.get("role"), "types": [block.get("type")
                           for block in message["content"] if isinstance(block, dict)]
                           if isinstance(message.get("content"), list) else ["text"]}
                           for message in body.get("messages", [])[-4:]]}
                if "count_tokens" not in self.path:
                    records.append(row)
                try:
                    # 只转发协议需要的会话标识，不保存认证头或用户正文。
                    headers = {key: value for key, value in self.headers.items()
                               if key.lower() in {"anthropic-version", "anthropic-beta", "x-session-id", "x-conversation-id"}}
                    with httpx.stream("POST", gateway_url + self.path, json=body, headers=headers,
                                      timeout=360, trust_env=False) as response:
                        row.update(status=response.status_code, provider=response.headers.get("x-gateway-provider"),
                                   account=response.headers.get("x-gateway-account"), target=response.headers.get("x-gateway-reason"))
                        self.send_response(response.status_code)
                        self.send_header("Content-Type", response.headers.get("content-type", "application/json"))
                        self.end_headers()
                        error_body = bytearray()
                        search_response = bytearray()
                        for chunk in response.iter_bytes():
                            if search and "web_search_20250305" in row["tool_types"]:
                                search_response.extend(chunk[:max(0, 2 * 1024 * 1024 - len(search_response))])
                            if response.status_code >= 400:
                                error_body.extend(chunk[:max(0, 4096 - len(error_body))])
                            self.wfile.write(chunk)
                            self.wfile.flush()
                        if search_response and response.status_code == 200:
                            if "text/event-stream" in response.headers.get("content-type", ""):
                                from llm_gateway.core.stream import SSESplitter
                                frames = [json.loads(data) for data in SSESplitter().feed(bytes(search_response))]
                                blocks = [f["content_block"] for f in frames if f.get("type") == "content_block_start"]
                                row["stream_errors"] = [f.get("error") for f in frames if f.get("type") == "error"]
                            else:
                                blocks = json.loads(search_response).get("content", [])
                            row["search_block_types"] = [b.get("type") for b in blocks]
                            ids = {b.get("id") for b in blocks if b.get("type") == "server_tool_use"}
                            results = [b for b in blocks if b.get("type") == "web_search_tool_result"]
                            row["server_search_pair"] = bool(results) and all(b.get("tool_use_id") in ids for b in results)
                            row["search_urls"] = [r["url"] for b in results if isinstance(b.get("content"), list)
                                                  for r in b["content"] if r.get("url")]
                        if error_body:
                            row["error_response"] = error_body.decode(errors="replace")
                except (httpx.HTTPError, OSError) as exc:
                    row["error"] = str(exc)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        receipt = {"status": "error", "scope": "native-client-search" if search else "native-client-seatmux", "requests": records,
                   "candidate_sha256": candidate_sha, "code_sha256": code_sha, "gateway_url": gateway_url}
        try:
            for _ in range(100):
                if gateway is not None and gateway.poll() is not None:
                    raise RuntimeError("隔离网关提前退出")
                try:
                    if httpx.get(gateway_url + "/healthz", timeout=1, trust_env=False).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            else:
                raise TimeoutError("隔离网关未就绪")
            endpoint = f"http://127.0.0.1:{server.server_port}"
            binding = {"ANTHROPIC_BASE_URL": endpoint, "ANTHROPIC_AUTH_TOKEN": "local-acceptance",
                "ANTHROPIC_API_KEY": "", "ANTHROPIC_DEFAULT_SONNET_MODEL": "agentos-superior",
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": "agentos-subordinate", "CLAUDE_CODE_SUBAGENT_MODEL": "agentos-subordinate",
                "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1", "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}
            agents = {"seatmux-worker": {"description": "SeatMux真实工具消费验收", "prompt": "按任务使用工具完成文件操作。",
                                        "tools": ["Read", "Write"], "model": "haiku"}}
            allowed = "WebSearch" if search else "Agent,Read,Write"
            proc = subprocess.run([cli, "-p", "搜索公开文档。" if search else "把文件验证任务交给seatmux-worker。", "--model", "sonnet",
                "--agents", json.dumps(agents, ensure_ascii=False), "--tools", allowed,
                "--allowedTools", allowed, "--settings", json.dumps({"env": binding}),
                "--output-format", "json", "--no-session-persistence"], check=False, cwd=workspace,
                env={**os.environ, **binding}, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=420)
            receipt.update(exit_code=proc.returncode, stderr=proc.stderr[-5000:])
            result = json.loads(proc.stdout) if proc.stdout.strip() else {}
            receipt.update(subtype=result.get("subtype"), is_error=result.get("is_error"),
                           permission_denials=result.get("permission_denials"), result=result.get("result"))
            copied = workspace / "output.txt"
            receipt["file_exact_match"] = copied.is_file() and copied.read_bytes() == (workspace / "input.txt").read_bytes()
            if search:
                source_text = json.dumps(client_sources, ensure_ascii=False)
                urls = [url for row in records for url in row.get("search_urls", [])]
                receipt["client_received_sources"] = bool(urls) and any(url in source_text for url in urls)
                receipt["search_client_result"] = source_text[:10000]
            (_check_search_result if search else _check_result)({**receipt, "status": "success"})
            receipt["status"] = "success"
        except Exception as exc:
            receipt["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            server.shutdown()
            server.server_close()
            if gateway is not None:
                gateway.terminate()
                try:
                    gateway.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    gateway.kill()
                    gateway.wait()
                log.close()
                receipt["gateway_exit_code"] = gateway.returncode
                receipt["gateway_log_tail"] = (workspace / "gateway.log").read_text()[-5000:]
            output.write_text(json.dumps(receipt, ensure_ascii=False, indent=2))
            output.chmod(0o600)
            print(json.dumps({k: v for k, v in receipt.items()
                              if k not in {"requests", "gateway_log_tail", "stderr", "result"}}, ensure_ascii=False))
        return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config/providers.live.yaml")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--gateway-url")
    parser.add_argument("--candidate-sha")
    parser.add_argument("--code-sha")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--search", action="store_true", help="验收真实 CLI WebSearch，而非文件工具闭环")
    args = parser.parse_args()
    if args.check:
        check(args.output.resolve(), candidate_sha=args.candidate_sha, code_sha=args.code_sha, search=args.search)
        print("native_messages=PASS")
    else:
        run(args.config.resolve(), args.output.resolve(), args.gateway_url,
            candidate_sha=args.candidate_sha, code_sha=args.code_sha, search=args.search)
