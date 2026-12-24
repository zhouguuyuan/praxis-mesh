# Agent 入口

PraxisMesh 提供平台中立的 CLI、SDK 和本地 API；部署不要求某一种 Agent 客户端。仓库开发约束见 [CLAUDE.md](CLAUDE.md)，部署的参数、JSON 契约和失败恢复统一维护在 [Agent 部署说明](docs/AGENT_DEPLOYMENT.md)。

## 安装和运行

仅在当前任务已授权安装依赖、创建本地实例并启动服务时执行。在源码根目录，一条命令为：

```bash
python3 scripts/bootstrap.py
```

这是**前台服务**。Agent 使用自己的长任务／后台终端能力持有进程，解析 stdout 的 JSON，等待 `status=ready`；stderr 是日志。`--no-serve` 的 `installed` 不能当作服务成功。不要把日志中的进程退出或一次模型响应当作业务验收。

完整源码路径需要 Linux、Python ≥3.11（含 venv）、Node ≥22.12 和 npm；拿到可信的含 UI wheel 时可用 `--wheel /path/to/package.whl`，无需 Node。完整部署包含 MCP、ACP、插件管理依赖及 JS/TS 解析器；获准向指定项目写入说明时加 `--project /path/to/root`，获准同时注册 Claude Code SessionStart 时加 `--with-client-hooks`。只需 Core/API 时显式 `--api-only`。[Orchestra 网关](packages/orchestra/)和 [MachinePilot 主机维护](packages/machinepilot/)同仓维护，分别安装；[市场部署](docs/PLUGINS.md#orchestra-可选插件)不会接管现有实例。默认向检测到的客户端安装 `praxismesh` 和 `praxismesh-skills`，不写 settings；仅需发现时加 `--no-client-skills`。如需替代自动部署、只接入指定客户端，可在同一命令加 `--client claude-code --client-home "$HOME"`（Codex 改用 `--client codex`）；producer 一并部署对应 skill 和受支持 hooks，保留无关配置，下一会话加载。`client-home` 是用户 HOME／项目根，不是 `.claude` 子目录。具体目录、令牌与健康检查见部署说明，不复制维护另一套安装步骤。

## 修改源码

```bash
python -m pip install -e '.[api,dev]'
python -m praxismesh --help
python -m pytest tests/test_bootstrap.py tests/test_serve_credentials.py tests/test_health_api.py -q
```

只运行与修改相关的测试，每批最多三个文件；重作业前测量资源。不默认调用真实模型、启用业务执行、修改用户设置或切换现有服务。生产授权与源码修改分开。

- 产品和 Python 包均为 `praxismesh`；共享领域行为从 `Platform` 调用，不另建 CLI/API 专属状态。
- [README](README.md) 给出产品与入口；[贡献指南](CONTRIBUTING.md) 给出开发流程；[组织说明](docs/ORGANIZATION.md) 解释 Agent／Role／Task 契约。
- 原生 Runtime 的权限与审批继续生效；本文件不是跨工具的权限批准。
