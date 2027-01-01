"""常驻服务的显式首次配置模式；空白控制台不是可执行模型配置。"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import socket

import yaml

from .config import ConfigError, GatewayConfig


EMPTY_CONFIGURATION = {"settings": {"env_file": ""}, "providers": {}, "model_aliases": {}}


def load_configuration(path, *, setup_mode=False):
    try:
        return GatewayConfig.load(path), False
    except ConfigError:
        # 只为部署器确切生成的空白配置提供控制台。任何其他坏配置都保留原错误。
        raw = yaml.safe_load(Path(path).read_text())
        if not setup_mode or raw != EMPTY_CONFIGURATION:
            raise
        return GatewayConfig(settings={"env_file": ""}, source_path=str(path)), True


def _service_listener(host, port):
    """systemd 持有监听副本，restart 期间内核排队新连接；显式 stop 释放。"""
    notify = os.environ.get("NOTIFY_SOCKET")
    if os.environ.get("LISTEN_PID") == str(os.getpid()) and os.environ.get("LISTEN_FDS"):
        if os.environ["LISTEN_FDS"] != "1" or os.environ.get("LISTEN_FDNAMES") != "orchestra-http":
            raise RuntimeError("未知 systemd 监听描述符；拒绝接管")
        listener = socket.socket(fileno=3)
        listener.set_inheritable(False)
        if listener.getsockname() != (host, port) or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
            listener.close()
            raise RuntimeError("systemd 监听地址与实例登记不符")
        return listener
    if not notify:
        return None
    listener = socket.create_server((host, port), backlog=2048)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
            channel.connect("\0" + notify[1:] if notify.startswith("@") else notify)
            socket.send_fds(channel, [b"FDSTORE=1\nFDNAME=orchestra-http"], [listener.fileno()])
    except BaseException:
        listener.close()
        raise
    return listener


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--host", choices=["127.0.0.1"], default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--setup-mode", action="store_true", help="仅允许确切的空白配置启动首次设置控制台，不启用模型")
    args = parser.parse_args(argv)
    cfg, setup_only = load_configuration(args.config, setup_mode=args.setup_mode)
    from .app import create_app
    import uvicorn
    # unit 的 WorkingDirectory 是登记目录；--config 可以位于其他目录。
    app = create_app(cfg, str(args.ledger), service_home=Path.cwd())
    if setup_only:
        from fastapi.routing import APIRoute
        def setup_health():
            return {"ok": True, "configured": False, "mode": "setup", "model_runtime": "unconfigured"}
        app.router.routes.insert(0, APIRoute("/healthz", setup_health, methods=["GET"]))
    listener = _service_listener(args.host, args.port)
    if listener is None:
        uvicorn.run(app, host=args.host, port=args.port)
    else:
        with listener:
            uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port)).run(sockets=[listener])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
