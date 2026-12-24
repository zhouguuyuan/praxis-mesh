# MachinePilot

**把电脑维护变成可预览、可授权、可追踪的任务。**

MachinePilot 是面向 Linux 开发者与自托管用户的本地优先维护平台：用一个 `mach` 命令和一套中文 Web 控制台管理清理、仓库、备份、健康、服务、文件整理、依赖与工作空间。确定性策略负责日常执行，AI 只在你选择的接入、诊断或复核阶段参与。

[快速开始](#快速开始) · [使用指南](docs/platform.md) · [部署与诊断](docs/deployment.md) · [参与贡献](CONTRIBUTING.md) · [共建方向](docs/community.md) · [English](README.md)

![MachinePilot 首次使用引导：启用健康插件、登记只读资源、核对后执行](docs/assets/console-onboarding.png)

*截图来自独立演示环境，不包含真实业务资源。另见[手机布局](docs/assets/console-mobile.png)。*

## 为什么用它

- **先看计划，再执行。** 配置、权限或文件身份变化会使旧计划失效，不拿过期预览继续写入。
- **权限属于资源。** 登记默认禁用；读取正文、写文件、联网、调用 AI、重启服务、永久删除各自授权。
- **按需选择 AI。** Harness 与 provider 分开配置；确定性维护流程可直接运行，模型辅助按需启用。
- **结果留在本机。** CLI 和 Web 共享配置、队列、执行历史与撤销记录；失败、部分完成、未知费用如实显示。

围绕明确登记的资源开展维护，让每次操作都有可核对的范围、权限和结果。

## 快速开始

只想检查本机计算资源？运行 `mach compute status`；[本机计算指南](docs/compute.md)介绍基准、并发预算及 CPU/内存剖析，无需启动控制台。

### 准备环境

- **Linux，Python 3.12+**。当前完整平台不承诺 Windows/macOS 支持。
- 新资源执行需要 **bubblewrap（`bwrap`）及可用的非特权 namespace**。例如 Debian/Ubuntu 可先安装 `bubblewrap`；仅打开界面不等于沙箱执行可用。
- 只有开发前端时才需要 Node.js。已提交的生产静态资源开箱可用。

```bash
git clone --branch perf/local-cost-20261215 https://github.com/zhouguuyuan/praxis-mesh.git
cd praxis-mesh/packages/machinepilot
python3 -m venv .venv
.venv/bin/python -m pip install '.[platform]'

# 独立演示配置，不覆盖已有资源，不启用后台定时任务
.venv/bin/mach --home "$PWD/.work/demo" serve --port 18787 --no-scheduler
```

打开 **http://127.0.0.1:18787/**。在总览点击“启用健康插件”，再点“添加只读健康资源”，按向导核对默认值。登记后资源仍未启用：打开详情，依次**探测 → 启用资源 → 预览 → 执行此计划**，然后在“活动”查看结果。

首次体验不调用模型、不修改受管文件、不创建业务 timer。按 `Ctrl+C` 停止演示服务；配置和历史保留在 `.work/demo`。

### 喜欢命令行？

在同一源码目录另开终端，所有命令使用相同的隔离配置：

```bash
MACH="$PWD/.venv/bin/mach"
DEMO="$PWD/.work/demo"
"$MACH" --home "$DEMO" plugin enable smart-health
"$MACH" --home "$DEMO" resource create --file examples/resources/host-health.yaml
"$MACH" --home "$DEMO" resource discover host
"$MACH" --home "$DEMO" resource enable host
"$MACH" --home "$DEMO" plan host
"$MACH" --home "$DEMO" run host --apply
"$MACH" --home "$DEMO" history
```

CLI 与向导是二选一的登记方式；若已经登记同名 `host`，不要再次创建。`plan` 不执行，`run --apply` 才递交任务。新增资源前先阅读[权限与恢复边界](docs/platform.md#八插件的权限与恢复边界)。

> 当前尚未发布 PyPI 包。请从源码安装，或在本包目录用 `python -m build --wheel` 构建 wheel，并以 `python -m pip install './dist/machinepilot-0.3.0-py3-none-any.whl[platform]'` 安装。需要模型 SDK 时再选择 `models` extras；安装 SDK 本身不配置凭据、不调用模型。

## 八个管理插件

| 插件 | 可以做什么 | 开始前要知道 |
| --- | --- | --- |
| SmartClean | 清理预览、可恢复隔离、归档与撤销；对接成熟专业清理 | 普通隔离不释放磁盘空间；专业永久清理不是回收站 |
| SmartGit | 变更审查；通过成熟领域策略维护仓库 | 新 YAML `maintain` 委托尚未实现，明确阻断 |
| SmartBackup | restic 备份、检查、快照、恢复到新目录、保留策略 | 需要 restic 与独立目标授权；SQLite 在线快照，数据库不盲拷贝 |
| SmartHealth | 主机指标、持续阈值/EWMA、可选异常诊断 | 正常零 AI 调用；不会擅自结束进程 |
| SmartService | systemd user / 已部署 rootless Compose 服务检查与受限恢复 | 仅登记服务；重启需授权、冷却和次数预算 |
| SmartOrganizer | 规则分类、根内不覆盖移动、撤销 | 正文读取与 AI 外发分别授权；冲突保留原文件 |
| SmartDependency | 依赖盘点、uv/pip/npm 候选副本验证与锁文件更新 | 不直接替换生产环境，不默认升级系统包 |
| SmartWorkspace | 有界发现项目、venv、worktree 与端口，生成其他插件提案 | 不根据文件年龄断言闲置；提案默认禁用且不继承权限 |

每个插件有独立 Schema、依赖检查和执行边界。详细示例、Runtime/provider 配置与扩展 SDK 见[平台指南](docs/platform.md)。

## 日常使用

- **八页控制台**：总览、资源、自动化、插件、扩展市场、运行时、活动、设置。
- **自动化**：手动、间隔/Cron、文件变化与健康异常；每个资源只有一个调度 owner，不重复触发既有 timer。
- **扩展**：安装、启停、固定版本更新、回退、卸载和保留版本恢复。附带本地示例索引，没有公共托管市场。
- **持久运行**：确认默认布局和权限后使用 `mach console install`；它会切换本机 Web unit，不是新用户必做步骤。部署与回退见[平台指南](docs/platform.md#安装部署与常见问题)。
- **已有 T-C/T-G 部署**：保留原策略、冻结、预算与调度 owner；参考[迁移和成熟引擎命令](docs/legacy.md)，不要用新手示例重建生产授权。

## 当前限制

这是 **0.3.0 早期版本**，适合先在可恢复的测试资源上体验，不应直接拿生产数据验证清理或更新。

- 新 YAML Git 写维护的 Runtime/角色/认证委托未完成；成熟 `git:owner/repo` 路径不等于任意 Harness 都可写维护。
- 平台 provider 映射由 MicroAgent 消费。CLI 使用自己的认证与明确模型；不支持的组合会拒绝保存，不静默回退。
- OpenCode、rootless Docker、云 restic 和付费模型未做完整真实环境验收；协议 fixture 不是生产可用性承诺。
- 部分联网适配仍有本地代理约定，首次只读健康体验不受影响。详见[网络限制](docs/platform.md#网络与代理)。
- 沙箱受操作系统限制时会阻断，不自动关闭安全机制。取消不等于撤销，未知发布结果不自动重放。

## 开发与反馈

[贡献指南](CONTRIBUTING.md)包含开发安装、前端构建、针对性测试与改动约束。普通问题请提交 [Issue](https://github.com/zhouguuyuan/praxis-mesh/issues/new/choose)，附版本和脱敏复现；安全问题请走[私密报告](SECURITY.md)，不要把凭据或私人策略贴到公开 Issue。

## 许可证

MachinePilot 自有代码采用 **[MIT](LICENSE)**。Baton 保留 Apache-2.0，React 与图标保留各自许可和版权；详见[第三方来源与许可](THIRD_PARTY.md)。
