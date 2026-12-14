"""Client capability entry points; invoke existing configuration producers only for explicit installation actions."""
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool


class IntegrationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client: Literal["claude-code", "codex"]
    scope: Literal["user", "project"] = "project"
    workspace_id: str | None = Field(default=None, min_length=1, max_length=200)
    bundle: Literal["platform", "skills"] = "skills"
    apply: StrictBool = False


def install_client_api(app, platform):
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
                raise HTTPException(422, "Project integration requires a selected workspace")
            root = project_root(body.workspace_id)
        else:
            if body.workspace_id is not None:
                raise HTTPException(422, "User integration rejects workspace_id to prevent installing into the wrong scope")
            root = Path.home()
        result = manage(action, client=body.client, client_home=root, scope=body.scope,
                        bundle=body.bundle, data_home=data_home(app.state.data_home), apply=body.apply)
        if result["status"] == "conflict":
            raise HTTPException(409, result)
        return result
