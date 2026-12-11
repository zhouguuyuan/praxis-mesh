# 名称与发布标识

2026-12-10 的有界公开检索结论：**AgentOS 不是唯一名称，不能宣称拥有该通用名称，也不能把同名项目当作本项目的发行渠道。** 这是一份工程命名评估，不是商标法律意见或包名可用性证明。

## 已存在的不同项目

以下链接均为各自项目的上游，与本仓不具有已确认的组织、版权或发行关系：

- [SapienXai/AgentOS](https://github.com/SapienXai/AgentOS)：基于 OpenClaw 的工作与 Agent 运营层，产品定位与本项目部分接近，同名混淆风险较高。
- [framerslab/agentos](https://github.com/framerslab/agentos)：TypeScript Agent 框架；不能将其 npm 包、文档站或商标当作本项目所有物。
- [open-agentos/agentos](https://github.com/open-agentos/agentos)：基于 GitHub Issues／Actions 的多 Agent 编排，协议与运行边界不同。
- [dongowu/agentos](https://github.com/dongowu/agentos)：Go 控制面与 Rust 运行面的 Agent 执行平台，不是本仓的上游或依赖。

以上仅证明存在同名公开项目，不代表穷尽所有名称、地区商标或商业产品。没有复制这些项目的品牌、图标或源码。

## 当前工程选择

- 用户于 2026-12-10 明确项目现名为 **PraxisMesh**；这取代此前沿用 `AgentOS` 产品名的工程选择。上文保留旧名称的有界检索事实，不把它当作 PraxisMesh 的名称或商标清权。
- 用户于 2026-12-11 明确选择正式改名并移除旧平台接口：Python distribution、import package 与唯一 CLI 均为 `praxismesh`，不提供 `agentos` 别名。项目配置为 `.praxismesh.toml`，数据根由 `PRAXISMESH_DATA_HOME` 或默认 XDG 路径下的 `praxismesh/` 选择；旧配置、数据和生产安装不自动搬迁。同日用户进一步要求直接删除旧架构：旧框架源码及其专属入口已移除，独立网关仍保留自己的契约；已版本化的持久 schema 标识不因删除旧源码而重写。
- 与其他同名 CLI 同机安装时优先使用隔离虚拟环境或 pipx；同名 import 不能在一个环境里通过安装顺序可靠区分。
- GitHub 目标仓库统一为 [`zhouguuyuan/praxis-mesh`](https://github.com/zhouguuyuan/praxis-mesh)，本地 `origin` 已同步到 `git@github.com:zhouguuyuan/praxis-mesh.git`。旧远端 `zhouguuyuan/AgentOS` 不再作为目标名称；当前活跃 checkout 的目录名不强行移动，以免破坏其他会话和开发工具的工作路径。
- 2026-12-10 初次查询时旧仓库不可解析、目标新仓返回 `404`；随后经维护者明确授权，GitHub 实际成功创建公开仓 [`zhouguuyuan/praxis-mesh`](https://github.com/zhouguuyuan/praxis-mesh)。这是创建已选定的新名称，不冒充已对不可访问旧仓库完成远端更名。准备与发布边界见 [公开仓准备](PUBLISHING.md)；提交上传、可访问性及 CI 仍须分别核实。
- 未发布 PyPI 或 npm 包，未预留域名，也未完成商标注册检索；GitHub 仓库创建不等于包名已可占用、商标已获准、CI 通过或正式版本发布。

产品名已由用户确定；购买域名、商标注册、技术入口／数据迁移和向包索引发布仍是维护者单独决定的事项，不能由产品更名自动获得授权。根 MIT 只授权本项目自有代码，不授予任何其他项目的名称、商标或服务权利。
