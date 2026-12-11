# 旧框架源码

`AgentOS/` 保存旧框架及其可选宿主集成。它不是当前 PraxisMesh 平台的第二份实现，不会随新平台 wheel 安装，也不是 `praxismesh` Core 的依赖。旧框架保留自身 `AgentOS` Python 包名、命令与部署契约，不为新平台提供 `agentos` 兼容别名。

当前平台位于仓库一级 `praxismesh/`，在仓库根执行：

```bash
python3 -m praxismesh --help
```

确实需要查看旧框架时，显式选择旧框架导入根；以下命令从仓库根运行：

```bash
PYTHONPATH=legacy python3 -m AgentOS --help
python3 scripts/deploy_host.py --help
```

部署工具的 `source_root` 仍指向整个仓库，旧包定位为 `legacy/AgentOS/`；独立 `llm_gateway/` 和宿主 skill 的来源不改到 `legacy/`。默认计划不写部署目标，实际部署仍须显式 `--apply`，不因源码重构自动触发。

生产安装 `~/.claude/AgentOS`、现有服务、凭据和旧数据均保持原位，不自动导入或迁移。详见 [源码与部署迁移](../docs/MIGRATION.md)。
