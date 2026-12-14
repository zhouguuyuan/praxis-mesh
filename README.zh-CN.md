# PraxisMesh

**Agent 执行，角色延续，人类决策。**

面向人类主导型 Agent 组织的本地优先框架，让职责、任务与知识跨越单次会话。

[![CI](https://github.com/zhouguuyuan/praxis-mesh/actions/workflows/ci.yml/badge.svg)](https://github.com/zhouguuyuan/praxis-mesh/actions/workflows/ci.yml)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[快速开始](#快速开始) · [持久任务](#让任务跨越一次会话) · [组织模型](docs/ORGANIZATION.md) · [参与贡献](CONTRIBUTING.md) · [English](README.md)

Agent 可以完成一轮回复，而项目仍需要持续负责的角色。PraxisMesh 将具体执行的 **Agent** 与持续承担职责的 **Role** 分开，让任务、检查点和共享知识随工作积累，由人类保留决策与授权。

## 为什么选择 PraxisMesh

- **工作拥有连续的记录。** Workspace、Task、Run、Events 与组织记忆连接在同一个平台中。
- **源码留在原处。** 一次安装连接多个项目，默认在本机保存项目数据、会话与记忆。
- **多个入口，共享状态。** CLI、Python SDK、本地 API 与 MCP 复用同一组平台服务。
- **执行方式明确选择。** 原生 Runtime 与可选集成连接到任务，沿用其认证、权限与审批。
- **从 Core 开始。** 最小核心使用 Python 与 SQLite；工作台、项目认知和外部集成按需添加。

**当前为开发版。** 已实现能力、未测范围和部署边界见[平台说明](docs/PLATFORM.md)。多 Agent 的质量与生产力收益需要实际对照实验，评测入口见[基准指南](benchmarks/README.md)。

## 快速开始

### 先体验 Core

准备 **Linux、Python 3.11+** 和支持 FTS5 的 SQLite。最小 Core 无第三方运行依赖。

```bash
git clone https://github.com/zhouguuyuan/praxis-mesh.git
cd praxis-mesh
python3 -m praxismesh --help
python3 -m praxismesh workspace list
```

先查看命令与当前本机工作空间，无需模型账号。登记自己的项目可使用 `workspace attach /path/to/project --kind persistent`；完整 CLI 示例见[使用指南](docs/usage.zh-CN.md#快速开始)。

### 打开工作台

完整源码部署还需要 **Node.js 22.12+、npm** 与 Python 的 `venv` 模块。在刚检出的源码目录运行：

```bash
python3 scripts/bootstrap.py --open-browser
```

脚本建立独立实例、构建工作台，并以前台进程启动本机服务。等待 `ready` JSON 后访问实际地址；认证信息写入私有实例文件。默认流程保留客户端现有配置，不调用模型。按 `Ctrl+C` 停止前台服务。

API-only、可信 UI wheel、实例目录和失败恢复见[部署指南](docs/AGENT_DEPLOYMENT.md)。客户端 skill 与 hooks 通过[显式接入流程](docs/CLIENT_INTEGRATION.md)安装。

## 让任务跨越一次会话

在源码根目录使用 SDK，可以先创建持久任务，再决定何时执行：

```python
from praxismesh.sdk import Platform

with Platform() as platform:
    workspace = platform.workspaces.attach("/path/to/project", kind="persistent")
    task = platform.create_task(
        workspace.id,
        "完善项目的入门示例",
        context="让命令与当前 CLI 保持一致。",
        constraints=("保留已有未提交修改",),
        acceptance=("文档中的示例可实际运行",),
    )
    print(task.id)
```

请替换为自己的项目路径。这段代码只记录任务；执行需要另行选择已安装的 Runtime，并满足权限和费用授权。角色、任职、认领、检查点与记忆的完整关系见[组织模型](docs/ORGANIZATION.md)。

## 各部分如何连接

```text
人类方向 → 持续角色 → 任务 → 明确选择的 Runtime
                 └── 知识、检查点与事件 ──┘
                              ↓
                 CLI · SDK · 本地 API · MCP
```

Core 管理共享状态与领域契约，Runtime 执行任务，插件扩展能力。[Orchestra](https://github.com/zhouguuyuan/orchestra) 与 [SeatMux](https://github.com/zhouguuyuan/SeatMux) 是分别维护的可选集成，各自管理配置、认证与部署。

| 深入了解 | 文档 |
| --- | --- |
| 设计理念与组织协作 | [理念](PHILOSOPHY.md) · [组织模型](docs/ORGANIZATION.md) |
| 平台服务与接口 | [平台](docs/PLATFORM.md) · [API](docs/API.md) |
| 上下文与项目理解 | [Context](docs/CONTEXT.md) · [项目认知](docs/PROJECT_INTELLIGENCE.md) |
| 执行与扩展 | [Runtime](praxismesh/runtime/README.md) · [插件](docs/PLUGINS.md) · [自动化](docs/AUTOMATION.md) |
| 详细操作与旧版迁移 | [使用指南](docs/usage.zh-CN.md) · [迁移](docs/MIGRATION.md) |

## 信任与执行边界

工作空间登记只建立工作关系，业务执行、生产变更与付费回退仍需各自授权。原生 Runtime 审批继续生效；应用层策略与插件声明须结合实际主机权限使用，不能替代操作系统沙箱。

默认数据留在本机；显式启用外部服务时，相关数据出口由对应集成决定。无法确认的运行结果保持 Unknown。旧版数据保留原处，迁移由使用者选择。

## 一起探索持续协作

欢迎分享一次交接中丢失的上下文、一份更容易跟随的入门示例，或一个聚焦的 Runtime 夹具。[贡献指南](CONTRIBUTING.md)说明开发流程，[共建建议](docs/community.md)提供可独立验证的起点。

[报告问题或提出建议](https://github.com/zhouguuyuan/praxis-mesh/issues/new/choose)时，请使用最小、脱敏的复现，保留私人记忆、项目地图与会话记录的隐私。

## 许可证

自有代码采用 [MIT](LICENSE)，依赖与参考项目保留各自许可，详见[第三方声明](THIRD_PARTY_NOTICES.md)。
