# 兼容宿主源码部署

源码主仓是开发与发布的唯一来源。`~/.claude/AgentOS` 是部署实例，不是需要回写或独立维护的源码树。新平台安装与此兼容部署分离，见仓库根 README。

## 布局

| 内容 | 位置 |
| --- | --- |
| 源码 | 本仓 `AgentOS/` |
| 宿主入口及项目登记 | `<宿主根>/agentos`、原项目目录 |
| 新共享框架包 | `<宿主根>/shared/AgentOS` |
| 旧业务布局 | 原位保留，仅用于兼容，不再作为新部署默认值 |
| 包部署记录与回退备份 | `<包目录>/.deployment/` |
| 宿主入口、Skill、Hook 安装记录 | `<宿主根>/.deployment/host-installs/` |

## 计划、部署、接入

在源码仓根目录运行：

```bash
# 默认只读目标；即使是全新宿主也不会创建目标目录。
python3 scripts/deploy_host.py --home ~/.claude/AgentOS

# 显式部署共享包；不修改入口/settings/网关/项目数据。
python3 scripts/deploy_host.py --home ~/.claude/AgentOS --apply
```

如目标已有不同内容，默认拒绝覆盖。核对后加 `--force`，现有生产者会先备份。不要为让状态变绿而修改部署记录。

需要切换兼容入口或更新 Skill/Hook 时，先检查安装计划：

```bash
python3 -m AgentOS.integrations.claude_code.user_host \
  --home ~/.claude/AgentOS install \
  --source-root "$PWD" \
  --package-root ~/.claude/AgentOS/shared/AgentOS \
  --adopt-launcher --dry-run
```

审阅并获得实际配置修改授权后，去掉 `--dry-run`。`--adopt-launcher` 只接受带 AgentOS 标记的旧入口，不覆盖无关文件。该步骤与源码部署不同，会涉及宿主 Skill 和 settings，不能由前一步的成功推断其已执行。

## 纳入与排除

部署复用 `AgentOS.environment.deployment.user_host`，没有另一套复制器：

- 纳入框架 Python 源码、随包 JSON Schema、`USER-HOST*.md`。
- 排除配置、测试、示例、隐藏目录、缓存、虚拟环境、网关。
- `coop/` 只纳入根 Python 文件和 `tools/`、`agentos/`，不搬协作分组产物。
- 不复制业务项目、注册、账本、密钥、会话、日志或下载的第三方源码。

源文件及部署目标必须满足现有普通文件、路径边界与漂移检查。构建清单使用原部署生产者已有的完整性机制，不为普通任务另建验收账本。

## 回退

使用部署输出的实际 `build_id`：

```bash
python3 scripts/deploy_host.py \
  --home ~/.claude/AgentOS --rollback BUILD_ID
```

只回退当前包部署；入口、Skill、settings 用宿主安装器自己的安装记录回退。若部署后有人修改了目标，漂移检测拒绝回滚，避免吞掉他人的工作。

## 验证

```bash
python3 -m pytest -o pythonpath=. -q \
  tests/test_source_deployment.py AgentOS/tests/test_user_host_install.py
```

测试使用临时宿主，覆盖计划零写、幂等、可导入资源、旧实例数据不动、回滚、共享布局优先、旧布局兼容及符号链接拒绝。它不连接模型、不启动生产服务，也不证明运行中的实例已加载本版本。
