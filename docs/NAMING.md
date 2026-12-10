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

- 保留用户指定的项目名 `AgentOS`；对外说明增加 **local-first, provider-neutral agent work platform**，避免把它写成唯一的“Agent 操作系统”。
- Python distribution 使用较明确的 `agentos-local-platform`，import package 与 CLI 分别保持 `agentos`／`agentos`，避免为更名破坏现有源码兼容。
- 与其他同名 CLI 同机安装时优先使用隔离虚拟环境或 pipx；同名 import 不能在一个环境里通过安装顺序可靠区分。
- GitHub 源码必须核对完整 owner/repository，不按大小写不敏感的裸名称判断来源。干净公开仓的创建、可访问性、提交及 CI 必须分别由实际 GitHub 结果证明，不能用本地包名代替。
- 未发布 PyPI 或 npm 包，未预留域名，也未完成商标注册检索；此处**不声称包名已可占用、商标已获准或 GitHub 已公开成功**。

正式品牌重命名、购买域名、商标注册和向包索引发布均是维护者单独决定的事项；开发过程不自动执行这些动作。根 MIT 只授权本项目自有代码，不授予任何其他项目的名称、商标或服务权利。
