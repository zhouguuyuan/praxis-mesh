"""Official ACP v1 SDK model negotiation with synthetic Agents, not actual models."""
from dataclasses import replace
import importlib.util
import json
import os
import subprocess
import sys

import pytest

from praxismesh.runtime.acp import ACPRuntime
from praxismesh.runtime.process import RuntimeRequest
from praxismesh.runtime.environments import WorktreeEnvironment


@pytest.fixture(scope="module")
def sdk_python():
    selected = os.environ.get("ACP_TEST_PYTHON")
    if selected:
        subprocess.run([selected, "-I", "-c", "import acp"], check=True)
        return selected
    if importlib.util.find_spec("acp"):
        return sys.executable
    pytest.skip("Requires official ACP SDK; select an isolated interpreter with ACP_TEST_PYTHON")


@pytest.fixture
def model_agent(tmp_path):
    script = tmp_path / "config_agent.py"
    script.write_text('''
import asyncio,json,sys
from pathlib import Path
from acp import Agent,run_agent,InitializeResponse,NewSessionResponse,PromptResponse
from acp.schema import AgentCapabilities,AgentMessageChunk,TextContentBlock,LoadSessionResponse,SetSessionConfigOptionResponse,ToolCallUpdate,PermissionOption
class ConfigAgent(Agent):
    def __init__(self): self.model="model-a"
    def on_connect(self,conn): self.conn=conn
    def options(self):
        values=[{"value":"model-a","name":"A"},{"value":"model-b","name":"B"}]
        if "--grouped" in sys.argv: values=[{"group":"native","name":"Native","options":values}]
        model={"id":"engine","name":"Model","type":"select","category":"model","currentValue":self.model,"options":values}
        mode={"id":"mode","name":"Permissions","type":"select","category":"mode","currentValue":"ask","options":[{"value":"ask","name":"Ask"},{"value":"allow","name":"Allow"}]}
        if "--missing" in sys.argv: return [mode]
        if "--wrong-category" in sys.argv: model.update(id="model",category="model_config")
        result=[model,mode]
        if "--ambiguous" in sys.argv: result.append({**model,"id":"image-model"})
        return result
    async def initialize(self,protocol_version,**kwargs):
        return InitializeResponse(protocol_version=protocol_version,agent_capabilities=AgentCapabilities(load_session=True))
    async def new_session(self,cwd,**kwargs):
        self.cwd=Path(cwd)
        return NewSessionResponse(session_id="config-session",config_options=self.options())
    async def load_session(self,cwd,session_id,**kwargs):
        self.cwd=Path(cwd)
        return LoadSessionResponse(config_options=self.options())
    async def set_config_option(self,config_id,session_id,value,**kwargs):
        self.cwd.joinpath("config-call.json").write_text(json.dumps({"config_id":config_id,"value":value,"session_id":session_id}))
        if "--reject" in sys.argv: raise ValueError("synthetic model selection rejected")
        assert config_id=="engine" and value in {"model-a","model-b"}
        if "--wrong-ack" not in sys.argv: self.model=value
        return SetSessionConfigOptionResponse(config_options=[] if "--empty-ack" in sys.argv else self.options())
    async def prompt(self,session_id,prompt,**kwargs):
        self.cwd.joinpath("prompt.marker").write_text(self.model)
        text=self.model
        if "--permission" in sys.argv:
            response=await self.conn.request_permission(session_id=session_id,
                tool_call=ToolCallUpdate(tool_call_id="synthetic",title="Synthetic permission"),
                options=[PermissionOption(option_id="once",name="Allow once",kind="allow_once")])
            text=response.outcome.outcome
        await self.conn.session_update(session_id=session_id,update=AgentMessageChunk(content=TextContentBlock(text=text)))
        return PromptResponse(stop_reason="end_turn")
asyncio.run(run_agent(ConfigAgent()))
''', encoding="utf-8")
    return script


def execute(tmp_path, sdk_python, model_agent, *flags, model="model-b", resumed=False):
    runtime = ACPRuntime(tmp_path / "state", python_executable=sdk_python,
                         agent_command=[sdk_python, "-I", str(model_agent), *flags])
    request = RuntimeRequest("acp_model", "synthetic input", tmp_path, timeout=5, model=model)
    if resumed:
        request = replace(request, session_id="existing-config-session")
    with runtime:
        runtime.start(request)
        events = list(runtime.events(request.run_id))
        result = runtime.wait(request.run_id, 5)
    return result, events


@pytest.mark.parametrize("grouped", [False, True])
def test_model_selected_from_advertised_native_options(tmp_path, sdk_python, model_agent, grouped):
    result, events = execute(tmp_path, sdk_python, model_agent, *(["--grouped"] if grouped else []))
    assert result.process_exit_code == 0 and result.error is None
    assert (tmp_path / "prompt.marker").read_text() == "model-b"
    call = json.loads((tmp_path / "config-call.json").read_text())
    assert call == {"config_id":"engine", "value":"model-b", "session_id":"config-session"}
    configured = [event.payload for event in events if event.kind == "runtime.configured"]
    assert configured == [{"requested_model":"model-b", "config_id":"engine", "session_id":"config-session"}]
    assert not any(event.kind == "usage.updated" for event in events)
    assert "served_model" not in configured[0]  # Configuration confirmation is not actual model execution evidence.
    raw = next(event.payload for event in events if event.kind == "runtime.native_event" and event.payload["type"] == "acp.model_selected")
    mode = next(option for option in raw["response"]["configOptions"] if option["category"] == "mode")
    assert mode["currentValue"] == "ask"


def test_load_session_options_are_used_for_explicit_resume(tmp_path, sdk_python, model_agent):
    result, events = execute(tmp_path, sdk_python, model_agent, resumed=True)
    assert result.process_exit_code == 0 and result.session_id == "existing-config-session"
    assert json.loads((tmp_path / "config-call.json").read_text())["session_id"] == "existing-config-session"
    assert sum(event.kind == "runtime.configured" for event in events) == 1


def test_no_model_request_does_not_change_native_configuration(tmp_path, sdk_python, model_agent):
    result, events = execute(tmp_path, sdk_python, model_agent, model=None)
    assert result.process_exit_code == 0 and (tmp_path / "prompt.marker").read_text() == "model-a"
    assert not (tmp_path / "config-call.json").exists()
    assert not any(event.kind == "runtime.configured" for event in events)


@pytest.mark.parametrize("flag,model,selection_called", [
    ("--missing", "model-b", False),
    ("--ambiguous", "model-b", False),
    ("--wrong-category", "model-b", False),
    ("", "unknown-model", False),
    ("--wrong-ack", "model-b", True),
    ("--empty-ack", "model-b", True),
    ("--reject", "model-b", True),
])
def test_unsupported_or_unconfirmed_selection_never_prompts_or_replays(tmp_path, sdk_python, model_agent, flag, model, selection_called):
    result, events = execute(tmp_path, sdk_python, model_agent, *([flag] if flag else []), model=model)
    assert result.process_exit_code == 2
    assert any(event.kind == "agent.error" for event in events)
    assert not any(event.kind in {"agent.turn_ended", "runtime.configured"} for event in events)
    assert not (tmp_path / "prompt.marker").exists()
    assert (tmp_path / "config-call.json").exists() is selection_called
    assert len(list((tmp_path / "state" / "runs").iterdir())) == 1


def test_acp_session_uses_prepared_worktree_not_dirty_original(tmp_path, sdk_python, model_agent):
    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=Test User",
                    "-c", "user.email=test@example.invalid", "commit", "-q", "--allow-empty", "-m", "fixture"], check=True)
    original = source / "uncommitted.txt"
    original.write_text("preserve dirty source")
    parent = tmp_path / "worktrees"
    with ACPRuntime(tmp_path / "state", python_executable=sdk_python,
                    agent_command=[sdk_python, "-I", str(model_agent)],
                    environment=WorktreeEnvironment(parent)) as runtime:
        request = RuntimeRequest("acp_worktree", "isolated ACP goal", source, model="model-b", timeout=5)
        runtime.start(request)
        events = list(runtime.events(request.run_id))
        result = runtime.wait(request.run_id, 5)
    assert result.process_exit_code == 0 and result.error is None
    markers = list(parent.rglob("prompt.marker"))
    assert len(markers) == 1 and markers[0].read_text() == "model-b"
    assert not (source / "prompt.marker").exists() and not (source / "config-call.json").exists()
    assert not (markers[0].parent / "uncommitted.txt").exists()
    assert original.read_text() == "preserve dirty source"
    assert any(event.kind == "runtime.configured" for event in events)


def test_model_selection_does_not_change_permission_policy(tmp_path, sdk_python, model_agent):
    result, events = execute(tmp_path, sdk_python, model_agent, "--permission")
    assert result.process_exit_code == 0
    assert sum(event.kind == "permission.denied" for event in events) == 1
    assert any(event.kind == "agent.message" and event.payload["text"] == "cancelled" for event in events)
    assert json.loads((tmp_path / "config-call.json").read_text())["config_id"] == "engine"
