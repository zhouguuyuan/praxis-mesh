# 贡献指南

PraxisMesh 是人类主导型 Agent 组织框架，采用模块化单体。Agent 执行，Role 延续，人类决策。优先复用现有 Agent Runtime 和成熟库，不重新实现推理循环，不把平台管理变成普通任务的强制门禁。

## 源码归属

- `praxismesh/`：2.0 平台核心、服务与 CLI。
- `apps/web/`：React 工作台，消费同一平台 API，不保存独立业务状态。
- `praxismesh/plugins/index.json`：市场可选插件固定版本索引；[orchestra](packages/orchestra/) 和 [machinepilot](packages/machinepilot/) 各自构建、测试和发布，不是平台内置依赖。网关市场版本更新见[插件说明](docs/PLUGINS.md#orchestra-可选插件)。

源码改动在本仓完成，验证后部署到实例。不要把用户目录安装副本当开发真源，也不要把业务项目或 SeatMux 的规则搬成全局平台权限。

## 开发与验证

平台安装和实际 CLI 命令以根 README 为准。包布局、入口和 Core 的针对性测试：

```bash
python3 -m pytest tests/test_praxismesh_naming.py tests/test_core.py -q
```

旧框架及其专属部署、技能和测试源码已删除；源码清理不卸载已有实例或删除用户数据。

前端：

```bash
npm --prefix apps/web ci --ignore-scripts
npm --prefix apps/web test
npm --prefix apps/web run build
npm --prefix apps/web run dev
```

浏览器测试使用 Playwright。可通过 `PRAXISMESH_BROWSER_EXECUTABLE` 显式指定已经安装的 Chromium，或使用 Playwright 的浏览器安装流程；不要复用个人浏览器会话或凭据。浏览器夹具只能证明前端消费，不能证明真实模型或平台后端已接通。

测试按实际改动选择，每批最多三个文件。运行重作业前检查 CPU、可用内存、swap、负载与磁盘，不并行堆叠重构建或整仓测试。

## 提交要求

- 一个属性只有一个状态源；CLI、API、MCP 和 Web 复用领域服务。
- 区分程序操作、局部模型理解和全局模型理解。角色偏好不是工具权限。
- 保留真实失败、权限拒绝和未知状态。退出码零、模型回合结束、进程消失都不是目标成功的充分条件。
- 不向仓库提交账号、token、live/candidate provider 配置、vault、账本、会话、业务数据、下载源码或运行日志。
- 依赖复用需记录来源与许可证；不把仅研究过的项目列为已集成，不复制许可证不兼容的实现。
- 说明实际改动、测试命令与未测边界。模型、远程环境或生产加载未验收时明确标为未验收。
- 公开前执行 `python3 -I tools/check_public_source.py --history`。检查覆盖工作树候选及本地全部可达 Git 历史，只报告命中位置，不上传内容；具体边界见 [公开仓准备](docs/PUBLISHING.md)。

## 插件与 Runtime

新增集成先实现公开扩展契约和能力协商；不支持的操作应明确拒绝，不能静默模拟。插件权限声明不是操作系统隔离，第三方执行代码需要显式信任和真实进程／工具边界。

默认不开启遥测，不自动上传用户项目，不自动开启付费回退，不接管原生客户端的登录和审批。敏感业务操作、生产切换、发布和删除用户数据仍需对应授权。
