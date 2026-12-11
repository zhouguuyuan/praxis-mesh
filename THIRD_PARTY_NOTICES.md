# 第三方组件与许可说明

PraxisMesh（原 AgentOS）自有源码按照根目录 [MIT License](LICENSE) 提供。该授权不改变任何第三方组件、模型权重、外部服务、商标或插件各自的许可与使用条款。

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
| MCP Python SDK | 可选 stdio 工具接口 | 实测 1.30.0 随包 LICENSE 为 MIT；[官方仓库](https://github.com/modelcontextprotocol/python-sdk)。其他安装版本仍以随包许可为准。 |
| Qdrant Client | 可选本地向量索引，不要求远程服务 | Apache-2.0；[许可证](https://github.com/qdrant/qdrant-client/blob/master/LICENSE) |
| SentenceTransformers | 可选本地 Embedding 加载器，不自动下载权重 | Apache-2.0；[许可证](https://github.com/huggingface/sentence-transformers/blob/master/LICENSE) |
| FastEmbed | `embeddings-onnx` 可选本地 Embedding 加载器；不随 Core 捆绑 | 实测 0.9.1：Apache-2.0，随包 LICENSE／NOTICE；[官方仓库](https://github.com/qdrant/fastembed)。模型权重条款独立，见下文。 |
| ONNX | `embeddings-onnx` 本地图与外部权重路径检查 | 实测 1.23.2：Apache-2.0，随包 LICENSE／NOTICE；[官方仓库](https://github.com/onnx/onnx)。NOTICE 另保留所链接第三方项目的版权与许可。 |
| ONNX Runtime | FastEmbed 的本地 CPU 推理运行库（传递依赖） | 实测 1.32.0：MIT，包内 `onnxruntime/LICENSE` 及 `ThirdPartyNotices.txt`；[官方仓库](https://github.com/microsoft/onnxruntime)。不能仅按主许可证重授权其所有第三方组件。 |
| BAAI/bge-m3 模型权重 | 用户单独取得的可选权重；不随本仓分发 | 模型卡声明 MIT；[模型卡](https://huggingface.co/BAAI/bge-m3)。具体权重版本随附的许可、版权和使用条款仍须保留，不由 AgentOS 根 MIT 重新授权。 |

2026-12-10 的上述新增版本核对来自已安装包的实际 METADATA、LICENSE 与 NOTICE，不是对未来版本或所有传递依赖的许可保证。FastEmbed 0.9.1 的 NOTICE 还列出采用 CC-BY-NC-4.0 的 Jina 模型和受 Gemma 条款约束的模型；本平台该路径仅显式加载本地 BGE-M3，不选用、不下载、不打包这些模型。Python 库的 Apache-2.0 不能推导为它支持的所有权重均可自由商用。若另行分发包含这些可选运行库的镜像或运行环境，必须连同各库实际随附的 LICENSE、NOTICE／ThirdPartyNotices 保留，不能只带根 MIT 或此摘要。

构建与测试工具（例如 Vite、TypeScript、Tailwind、Playwright、pytest、setuptools、packaging）及其传递依赖同样保留自身许可证。上表不是完整传递依赖清单；分发预编译前端、容器镜像或捆绑运行环境时，必须包含实际打包依赖的版权和许可文本，不能只携带这一摘要。

`tools/prepare_web.py` 从显式 Web 工程的锁定依赖和已安装包收集运行时依赖，以及 Vite／esbuild／Rollup／Rolldown 构建器辅助代码的 LICENSE／NOTICE 文本，写入随 wheel／sdist 分发的 `_web/assets/third-party-licenses.txt`。缺少应保留的许可文本时构建准备失败，不凭 SPDX 标签编造许可证。该文件可通过工作台同源 `/assets/third-party-licenses.txt` 查看；准备步骤不启动 Node、不下载依赖、不宣称穷尽未来插件或其他分发方式的法律审查。

`react-compiler-runtime@1.0.0` 的 npm 发布遗漏独立 LICENSE；源码文件头明确指向源码树根许可证。`apps/web/licenses/` 保留其 npm 元数据 `gitHead=5c15c1cd3442f28044217703b5625f98c40042ee` 对应 [官方原文](https://raw.githubusercontent.com/facebook/react/5c15c1cd3442f28044217703b5625f98c40042ee/LICENSE)，以及版本／来源说明。准备工具仅为这个确切包和版本使用此原文；其他缺失或版本变化继续失败，不凭 SPDX 标签推定授权。

## 设计参考，没有复制对应应用源码

- [Aider Repository Map](https://github.com/Aider-AI/aider)：参考符号、依赖和预算化地图的思路。
- [Repomix](https://github.com/yamadashy/repomix)：参考忽略规则与有界工程投影。
- [Serena](https://github.com/oraios/serena)：应用为 GPL-3.0-or-later，SolidLSP 为 MIT；本仓仅参考公开设计，不复制 GPL 应用实现。
- [Tree-sitter](https://github.com/tree-sitter/py-tree-sitter)：跨语言解析候选；采用具体依赖时遵守其安装版本许可证。
- Git、OpenSSH、Docker 与原生 Agent CLI：通过已安装命令或公开接口调用，不随本仓复制其可执行程序。

历史 AgentOS 与独立 llm_gateway 通用源码从用户自己的部署实例按白名单迁入；业务实例、凭据、下载的第三方树、旧 Git 历史没有迁入。没有因为目录迁移而删除真实第三方版权标记。新增外部代码时，贡献者须记录来源、原许可证和修改情况，不得把未知来源或不兼容许可代码改成 MIT。

根目录 MIT 的选择已明确；名称／商标检索、外部模型服务条款和未来新增插件的安全与许可仍需分别处理。这份说明不声称完成所有版本与所有下游分发场景的法律审查。
