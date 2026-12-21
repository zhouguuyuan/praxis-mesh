# PraxisMesh

**Agents act. Roles persist. Humans decide.**

[快速开始](#快速开始) · [英文首页](README.md) · [操作指南](docs/usage.zh-CN.md) · [参与贡献](CONTRIBUTING.md)

PraxisMesh 是本机优先的人机协作开发工作台。把现有代码仓接入工作空间，写清任务和验收条件，选择执行环境，再根据运行记录和实际结果决定是否通过。一次安装可连接多个项目，源码留在原处。

## 用一次发布检查认识工作台

1. **定位改动。** 切换到待发布的工作空间，对照项目地图、代码变更和共享记忆，找到受影响的模块。
2. **留下可接手的任务。** 写明“检查发布清单”，把“附测试结果、列出未通过项”作为验收条件。用[角色与检查点](docs/ORGANIZATION.md)交接职责，换会话后也能接着做。
3. **选择执行方式。** 明确选择 Runtime。连接[模型服务](docs/GATEWAY_WORKBENCH.md)后可查看运行中的模型池和已报告的额度。保存候选顺序不会发布配置，创建任务也不会自动调用模型。
4. **核对结果。** 根据运行日志、事件和实际报告的费用检查结果。进程退出不等于完成验收，未上报的费用不当作零。

CLI、Python SDK、[本机 API](docs/API.md) 和 MCP 共用平台服务。受管作业共享 CPU 和内存预算，查看可用量不等于预留资源。

## 工作台预览

[集成工作台开发分支](https://github.com/zhouguuyuan/praxis-mesh/tree/perf/local-cost-20261215)将任务、运行记录、本机算力和模型调度放到同一个入口。按 **Ctrl / ⌘ + K** 可以搜索页面、当前工作空间的任务和目录。下图取自该分支，**不是 `main` 默认安装的界面**。[查看 `main` 的英文任务页](docs/images/console.png)。

![工作台概览：当前任务、最近运行、本机可用算力和模型池](docs/images/workbench-overview.png)

*截图均为合成示例数据。[查看手机浅色布局](docs/images/workbench-mobile.png)。*

## 快速开始

以下命令安装 `main`。源码部署需要 Linux、Python 3.11+（含 venv）、支持 FTS5 的 SQLite、稳定版 Rust 与 Cargo、C 链接器，以及 Node.js 22.12+ 和 npm。排序融合与向量校验依赖[原生扩展](native/README.md)，没有 Python 回退。

```bash
git clone https://github.com/zhouguuyuan/praxis-mesh.git
cd praxis-mesh
python3 scripts/bootstrap.py --open-browser
```

出现 `ready` 后使用本机浏览器，按 `Ctrl+C` 停止前台服务。如果已有运行中的实例，直接用 `praxismesh open`，无需再次安装。仅体验命令行可看[无需模型的示例](README.md#explore-core-without-a-model)。

平台默认在本机保存项目记录。外部 Runtime 和可选插件有自己的数据与授权边界，原生审批仍然有效。当前为开发版，请查阅[部署说明](docs/AGENT_DEPLOYMENT.md)、[能力范围](docs/PLATFORM.md)和 [MIT 许可](LICENSE)。
