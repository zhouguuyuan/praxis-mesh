# 第三方组件与许可说明

AgentOS 自有源码按照根目录 [MIT License](LICENSE) 提供。该授权不改变任何第三方组件、模型权重、外部服务、商标或插件各自的许可与使用条款。

## 依赖不等于源码归属

本仓不 vendor SeatMux、现有 Agent CLI、Embedding 模型或下面参考项目的源码。Python 与 npm 依赖通过各自包管理器安装，原有版权与许可证应随依赖保留；不能把根目录 MIT 当作对这些项目重新授权。

| 直接使用的组件 | 使用方式 | 许可证／来源 |
| --- | --- | --- |
| React、React DOM | Web 界面，版本由 package-lock.json 固定 | MIT；各安装包的 LICENSE |
| Radix Dialog | 可访问弹窗 | MIT；@radix-ui/react-dialog 安装包 |
| TanStack Query | 前端服务端状态 | MIT；@tanstack/react-query 安装包 |
| React Flow | 项目结构图 | MIT；@xyflow/react 安装包 |
| xterm.js、Fit Addon | 终端显示与尺寸适配 | MIT；@xterm/xterm、@xterm/addon-fit 安装包 |
| Lucide | 图标 | ISC；lucide-react 安装包 |
| FastAPI | 可选 HTTP／WebSocket 适配层 | MIT；[官方仓库](https://github.com/fastapi/fastapi) |
| Uvicorn | 可选本地 ASGI 服务 | BSD-3-Clause；[许可证](https://github.com/encode/uvicorn/blob/main/LICENSE.md) |
| ACP Python SDK | 可选官方 Agent 协议客户端 | Apache-2.0；[许可证](https://github.com/agentclientprotocol/python-sdk/blob/main/LICENSE) |
| MCP Python SDK | 可选 stdio 工具接口 | 以安装版本自带许可证为准；[官方仓库](https://github.com/modelcontextprotocol/python-sdk) |
| Qdrant Client | 可选本地向量索引，不要求远程服务 | Apache-2.0；[许可证](https://github.com/qdrant/qdrant-client/blob/master/LICENSE) |
| SentenceTransformers | 可选本地 Embedding 加载器，不自动下载权重 | Apache-2.0；[许可证](https://github.com/huggingface/sentence-transformers/blob/master/LICENSE) |
| BAAI/bge-m3 模型权重 | 用户单独取得的可选权重；不随本仓分发 | 模型卡声明 MIT；[模型卡](https://huggingface.co/BAAI/bge-m3)。具体权重版本随附的许可、版权和使用条款仍须保留，不由 AgentOS 根 MIT 重新授权。 |

构建与测试工具（例如 Vite、TypeScript、Tailwind、Playwright、pytest、setuptools、packaging）及其传递依赖同样保留自身许可证。上表不是完整传递依赖清单；分发预编译前端、容器镜像或捆绑运行环境时，必须包含实际打包依赖的版权和许可文本，不能只携带这一摘要。

## 设计参考，没有复制对应应用源码

- [Aider Repository Map](https://github.com/Aider-AI/aider)：参考符号、依赖和预算化地图的思路。
- [Repomix](https://github.com/yamadashy/repomix)：参考忽略规则与有界工程投影。
- [Serena](https://github.com/oraios/serena)：应用为 GPL-3.0-or-later，SolidLSP 为 MIT；本仓仅参考公开设计，不复制 GPL 应用实现。
- [Tree-sitter](https://github.com/tree-sitter/py-tree-sitter)：跨语言解析候选；采用具体依赖时遵守其安装版本许可证。
- Git、OpenSSH、Docker 与原生 Agent CLI：通过已安装命令或公开接口调用，不随本仓复制其可执行程序。

历史 AgentOS 与独立 llm_gateway 通用源码从用户自己的部署实例按白名单迁入；业务实例、凭据、下载的第三方树、旧 Git 历史没有迁入。没有因为目录迁移而删除真实第三方版权标记。新增外部代码时，贡献者须记录来源、原许可证和修改情况，不得把未知来源或不兼容许可代码改成 MIT。

根目录 MIT 的选择已明确；名称／商标检索、外部模型服务条款和未来新增插件的安全与许可仍需分别处理。这份说明不声称完成所有版本与所有下游分发场景的法律审查。
