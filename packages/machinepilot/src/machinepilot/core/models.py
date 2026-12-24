"""跨插件共享的严格数据契约；权限不从自然语言推断。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, strict=True)


def validation_details(error):
    """API 与 CLI 只展示校验字段和原因，不回显被拒绝的输入值。"""
    return '\n'.join(('.'.join(map(str, issue['loc'])) or 'request') + ': ' + issue['msg']
                     for issue in error.errors())


class Settings(Model):
    theme: Literal['system', 'light', 'dark']
    notifications: bool
    locale: Literal['zh-CN'] = 'zh-CN'


class Permissions(Model):
    read_content: bool = False
    write: bool = False
    trash: bool = False
    archive: bool = False
    permanent_delete: bool = False
    ai: bool = False
    network: bool = False
    backup: bool = False
    restore: bool = False
    service_restart: bool = False
    dependency_update: bool = False
    git_commit: bool = False
    git_merge: bool = False
    git_push: bool = False
    deploy: bool = False
    read_paths: list[str] = Field(default_factory=list)
    write_paths: list[str] = Field(default_factory=list)

    @field_validator("read_paths", "write_paths")
    @classmethod
    def paths(cls, values):
        for value in values:
            path = Path(value).expanduser()
            if not path.is_absolute() or str(path.absolute()) != str(path.resolve()) or path == Path("/"):
                raise ValueError("授权路径必须是无符号链接的非根绝对路径")
        return values


class Schedule(Model):
    owner: Literal["daemon", "systemd", "manual"] = "manual"
    trigger: Literal["interval", "cron", "file", "anomaly", "manual"] = "manual"
    interval_seconds: float = Field(default=3600, ge=5, le=31536000)
    cron: str | None = None
    timezone: str = "local"
    coalesce: bool = True
    debounce_seconds: float = Field(default=3, ge=0.1, le=3600)
    timeout_seconds: int = Field(default=600, ge=1, le=86400)
    event_source: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    unit: str | None = None

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        if value != "local":
            try:
                ZoneInfo(value)
            except (ValueError, ZoneInfoNotFoundError) as error:
                raise ValueError("timezone 需要 local 或有效的 IANA 时区名称") from error
        return value

    @model_validator(mode="after")
    def valid_trigger(self):
        if self.trigger == "cron":
            if not self.cron:
                raise ValueError("cron 触发需要表达式")
            from apscheduler.triggers.cron import CronTrigger
            try:
                CronTrigger.from_crontab(self.cron)
            except ValueError as error:
                raise ValueError("无效的五字段 Cron 表达式：" + str(error)) from error
        if self.trigger == "anomaly" and not self.event_source:
            raise ValueError("异常触发必须声明来源资源 id")
        if self.owner == "systemd" and (not self.unit or not self.unit.strip()):
            raise ValueError("systemd owner 需要明确 unit")
        return self


class Resource(Model):
    schema_version: Literal[1] = 1
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    plugin: str = Field(pattern=r"^smart-[a-z][a-z0-9-]{0,47}$")
    name: str = Field(min_length=1, max_length=160)
    path: str | None = None
    enabled: bool = False
    policy: dict[str, Any] = Field(default_factory=dict)
    permissions: Permissions = Field(default_factory=Permissions)
    schedule: Schedule = Field(default_factory=Schedule)
    runtimes: dict[Literal["bootstrap", "operate", "reconcile"], str] = Field(default_factory=dict)
    revision: int = Field(default=1, ge=1)

    @field_validator("name")
    @classmethod
    def nonblank_name(cls, value):
        if not value.strip():
            raise ValueError("资源名称不能只包含空白字符")
        return value

    @field_validator("path")
    @classmethod
    def safe_root(cls, value):
        if value is not None:
            path = Path(value).expanduser()
            if not path.is_absolute() or path.resolve() != path.absolute():
                raise ValueError("资源路径必须是无符号链接的绝对路径")
            if path == Path("/") or path in Path.home().parents or path == Path.home():
                raise ValueError("不能将根目录或整个 HOME 注册为文件资源")
            return str(path)
        return value


class Manifest(Model):
    id: str = Field(pattern=r"^smart-[a-z][a-z0-9-]{0,47}$")
    name: str
    version: str = Field(pattern=r"^\d+\.\d+\.\d+(?:[-+][a-zA-Z0-9.-]+)?$")
    api_version: Literal[1] = 1
    type: Literal["management-plugin", "runtime-provider", "policy-pack"] = "management-plugin"
    entrypoint: str = "plugin.py"
    description: str = ""
    resource_types: list[str] = Field(default_factory=list)
    triggers: list[str] = Field(default_factory=lambda: ["manual", "interval", "cron"])
    permissions: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    license: str | None = None

    @field_validator("entrypoint")
    @classmethod
    def relative_entry(cls, value):
        path = Path(value)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise ValueError("插件入口必须是包内相对路径")
        return value


class ActionPlan(Model):
    preview_id: str | None = None
    resource_id: str
    plugin: str
    action: str = "operate"
    configuration: dict[str, Any]
    snapshot: dict[str, Any] = Field(default_factory=dict)
    actions: list[dict[str, Any]] = Field(default_factory=list)
    required_permissions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    status: Literal["ready", "unchanged", "blocked", "incomplete"] = "ready"


class ExecutionResult(Model):
    status: Literal["success", "skipped", "partial", "failed", "blocked", "cancelled", "unknown"]
    message: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    undo_available: bool = False


class AgentRequest(Model):
    task: str = Field(min_length=1, max_length=65536)
    context: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any]
    allowed_tools: list[str] = Field(default_factory=list)
    read_paths: list[str] = Field(default_factory=list)
    allow_content: bool = False
    timeout_seconds: int = Field(default=120, ge=1, le=1800)
    max_turns: int = Field(default=8, ge=1, le=32)
    max_input_bytes: int = Field(default=131072, ge=1024, le=1048576)
    max_output_tokens: int = Field(default=4096, ge=128, le=16384)
    model: str | None = None


class AgentResult(Model):
    status: Literal["success", "failed", "blocked", "incomplete"]
    output: dict[str, Any] | None = None
    provider: str | None = None
    model: str | None = None
    usage: dict[str, Any] | None = None
    cost_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    duration_seconds: float = 0
    error: str | None = None
