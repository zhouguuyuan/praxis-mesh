"""Isolated official SDK client; stdout emits structured facts only and executes no client tools."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys


def emit(kind, **payload):
    print(json.dumps({"type": kind, **payload}, ensure_ascii=False), flush=True)


def serialize(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", by_alias=True, exclude_none=True)
    return value


async def select_model(connection, session_id, session, requested_model):
    """Consume only Agent-published model options; aliases do not establish which model executed."""
    candidates = [option for option in (session.config_options or [])
                  if option.type == "select" and option.category == "model"]
    if len(candidates) != 1:
        raise ValueError("ACP model selection requires one explicit category=model option; never guess mode or permission options")
    option = candidates[0]
    values = []
    for item in option.options:
        if hasattr(item, "options"):
            values.extend(value.value for value in item.options)
        else:
            values.append(item.value)
    if requested_model not in values:
        raise ValueError("Requested model is absent from Agent-published choices; no fallback")
    response = await connection.set_config_option(
        config_id=option.id, session_id=session_id, value=requested_model,
    )
    acknowledged = [updated for updated in response.config_options
                    if updated.id == option.id and updated.type == "select"
                    and updated.category == "model" and updated.current_value == requested_model]
    if len(acknowledged) != 1:
        raise ValueError("Agent did not confirm requested model configuration; no prompt or retry")
    emit("acp.model_selected", session_id=session_id, config_id=option.id,
         requested_model=requested_model, response=serialize(response))


async def drive(args, prompt):
    # Install cancellation signal handlers before optional imports, without adding tool permissions.
    cancelled = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGUSR1, cancelled.set)
    try:
        from acp import PROTOCOL_VERSION, Client, spawn_agent_process
        from acp.schema import ClientCapabilities, DeniedOutcome, RequestPermissionResponse, TextContentBlock
    except ImportError as exc:
        emit("acp.error", code="sdk_unavailable", message=str(exc))
        return 2

    class PlatformClient(Client):
        async def session_update(self, session_id, update, **kwargs):
            emit("acp.session_update", session_id=session_id, update=serialize(update))

        async def request_permission(self, session_id, tool_call, options, **kwargs):
            emit("acp.permission_denied", session_id=session_id,
                 tool_call=serialize(tool_call), options=[serialize(item) for item in options])
            return RequestPermissionResponse(outcome=DeniedOutcome())

    command = json.loads(args.agent_json)
    if not isinstance(command, list) or not command or not all(isinstance(arg, str) for arg in command):
        emit("acp.error", code="invalid_agent_command")
        return 2
    native_process = None
    try:
        async with spawn_agent_process(
            PlatformClient(), *command, cwd=args.cwd, env=dict(os.environ),
            transport_kwargs={"stderr": None, "limit": 1024 * 1024, "shutdown_timeout": 0.4},
        ) as (connection, native_process):
            initialized = await connection.initialize(
                protocol_version=PROTOCOL_VERSION, client_capabilities=ClientCapabilities(),
            )
            emit("acp.initialized", response=serialize(initialized))
            if initialized.protocol_version != PROTOCOL_VERSION:
                raise ValueError("ACP protocol version mismatch")
            if args.session:
                if not initialized.agent_capabilities.load_session:
                    emit("acp.error", code="unsupported_resume", message="Agent did not declare session/load")
                    return 2
                session = await connection.load_session(cwd=args.cwd, session_id=args.session, mcp_servers=[])
                session_id = args.session
            else:
                session = await connection.new_session(cwd=args.cwd, mcp_servers=[])
                session_id = session.session_id
            emit("acp.session_started", session_id=session_id, resumed=bool(args.session))
            if cancelled.is_set():
                emit("acp.cancel_requested", session_id=session_id)
                await connection.cancel(session_id=session_id)
                return 0
            if args.model is not None:
                await select_model(connection, session_id, session, args.model)
            if cancelled.is_set():
                emit("acp.cancel_requested", session_id=session_id)
                await connection.cancel(session_id=session_id)
                return 0
            turn = asyncio.create_task(connection.prompt(
                session_id=session_id, prompt=[TextContentBlock(text=prompt)],
            ))
            cancellation = asyncio.create_task(cancelled.wait())
            try:
                completed, _ = await asyncio.wait({turn, cancellation}, return_when=asyncio.FIRST_COMPLETED)
                if cancellation in completed and not turn.done():
                    emit("acp.cancel_requested", session_id=session_id)
                    await connection.cancel(session_id=session_id)
                response = await turn
                emit("acp.prompt_finished", session_id=session_id, response=serialize(response))
            finally:
                cancellation.cancel()
                if not turn.done():
                    turn.cancel()
                await asyncio.gather(turn, cancellation, return_exceptions=True)
        emit("acp.agent_process_exited", native_exit_code=native_process.returncode)
        return 0
    except Exception as exc:
        emit("acp.error", code=type(exc).__name__, message=str(exc))
        if native_process is not None:
            emit("acp.agent_process_exited", native_exit_code=native_process.returncode)
        return 2
    finally:
        loop.remove_signal_handler(signal.SIGUSR1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent-json", required=True)
    parser.add_argument("--cwd", default=os.getcwd())
    parser.add_argument("--session")
    parser.add_argument("--model")
    args = parser.parse_args()
    prompt = sys.stdin.read()
    return asyncio.run(drive(args, prompt))


if __name__ == "__main__":
    raise SystemExit(main())
