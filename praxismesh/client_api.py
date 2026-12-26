"""客户端能力入口；仅明确提交安装动作时调用既有配置 producer。"""
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool


class IntegrationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client: Literal["claude-code", "codex", "pi"]
    scope: Literal["user", "project"] = "project"
    workspace_id: str | None = Field(default=None, min_length=1, max_length=200)
    bundle: Literal["platform", "skills"] = "skills"
    apply: StrictBool = False


class AgentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client: Literal["claude-code", "codex", "dsh", "opencode"]
    workspace_id: str | None = Field(default=None, min_length=1, max_length=200)
    apply: StrictBool = False


def install_client_api(app, platform):
    def installed():
        with platform() as service:
            return {row["runtime"] for row in service.runtime_capabilities() if row["installed"]}

    @app.get("/api/agent-setup")
    def agents():
        from .agent_setup import inventory
        return {"agents": inventory(installed())}

    @app.post("/api/agent-setup/{action}")
    def setup(action: Literal["install", "uninstall"], body: AgentInput):
        from .agent_setup import deploy
        from .core.store import data_home
        workspace = None
        if action == "install":
            if body.client not in installed():
                raise HTTPException(409, "未检测到所选 Agent，请刷新列表")
            if body.client in ("claude-code", "codex"):
                workspace = body.workspace_id
                if not workspace or not project_root(workspace):
                    raise HTTPException(422, "请先选择 MCP 绑定的工作空间")
        try:
            return deploy(body.client, data_home(app.state.data_home), workspace,
                          remove=action == "uninstall", apply=body.apply)
        except (ValueError, TypeError, OSError) as exc:
            raise HTTPException(409, str(exc)) from None

    def project_root(workspace_id):
        if workspace_id is None:
            return None
        with platform() as service:
            return service.workspaces.get(workspace_id).root

    @app.get("/api/client-capabilities")
    def client_capabilities(workspace_id: str | None = None):
        from .client_capabilities import discover
        from .client_catalog import recommendations
        return {**discover(project_root=project_root(workspace_id)), "recommendations": recommendations()}

    @app.post("/api/client-integrations/{action}")
    def client_integration(action: Literal["plan", "status", "install", "uninstall"], body: IntegrationInput):
        from .client_install import manage
        from .core.store import data_home
        if body.scope == "project":
            if body.workspace_id is None:
                raise HTTPException(422, "项目级接入必须选择工作空间")
            root = project_root(body.workspace_id)
        else:
            if body.workspace_id is not None:
                raise HTTPException(422, "用户级接入不接受 workspace_id，避免误装作用域")
            root = Path.home()
        result = manage(action, client=body.client, client_home=root, scope=body.scope,
                        bundle=body.bundle, data_home=data_home(app.state.data_home), apply=body.apply)
        if result["status"] == "conflict":
            raise HTTPException(409, result)
        return result
