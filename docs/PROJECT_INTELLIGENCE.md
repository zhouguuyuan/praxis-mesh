# Project Intelligence

`Platform.scan()`、`praxismesh map scan` 与工作台读取同一份结构化地图；确定性提取不调用模型、不运行项目代码，地图缺失或过期不是普通任务的门禁。

## 使用

```bash
python -m praxismesh map scan WSP_ID
python -m praxismesh map show WSP_ID --markdown
```

Python 使用标准库 AST，Core 无第三方依赖。可选 JS/JSX、TS/TSX、MJS/CJS、MTS/CTS 提取使用 Tree-sitter：

```bash
python -m pip install -e '.[intelligence]'
python -m praxismesh map scan WSP_ID
```

可复现依赖组合为 `tree-sitter==0.26.1`、`tree-sitter-javascript==0.25.0`、`tree-sitter-typescript==0.23.2`。未安装、版本不兼容或依赖无法加载时，文件仍进入 Physical Map，`analysis.status=unsupported`，`semantic.parser_capabilities` 给出原因，不伪造空 AST 成功。

只从当前解释器的系统/用户安装目录加载语法依赖，不从被扫描项目的 CWD、`tree_sitter.py` 或本地伪造 dist-info 发现执行代码。依赖安装由用户选择，不因扫描而自动下载、安装或调用模型。

## 同一地图的三层数据

- **Physical**：稳定文件/区域 ID、相对路径、目录、语言、增量版本。ID 不随扫描时间、遍历顺序、前置注释或工程绝对位置变化；跨 Workspace 消费仍须加 `workspace_id` 作用域。
- **Semantic**：Python AST，及已安装时的 JS/TS 函数、类、方法、命名箭头函数、接口、类型、枚举、命名空间与字面量依赖。字符串和注释中的伪声明不成为符号。模型局部摘要和全局区划仍由现有显式 `semantic_service` 提供；静态解析不等于模型理解或实际运行验证。
- **Operational**：入口、配置中观测的测试方法、包依赖、Git 信息。解析器不执行源文件、package scripts、构建、测试或入口。

Markdown 从同一份地图派生，已有模型理解时展示真实的理解状态、模块职责及全局功能区划，并标为模型推断、未验证；没有理解时保留 unknown。不会把模型摘要当运行成功。

JS/TS 依赖支持静态 import、re-export、字面量 `require()` 和字面量动态 `import()`。相对路径映射到实际观测文件，支持扩展名/index 候选及 NodeNext 的 `.js→.ts/.tsx`、`.mjs→.mts`、`.cjs→.cts` 源码候选。多个匹配保留 `ambiguous`，单个匹配仍仅为 `candidate`；均为 `runtime_verified=false`。不猜测 TypeScript paths、bundler alias、包解析、条件 exports、动态拼接路径或跨根目录引用。复杂转义字面量保持未解析。

## 增量与失败边界

内容指纹只用于索引失效，不是安全、审查或任务成功证明。缓存复用同时要求源码内容、提取预算与 `parser_revision` 一致；安装可选解析器、语法版本变化、提取算法变化或缩小符号预算都会重新提取，即使源文件内容没变。文件级 `incremental.unchanged` 只表示内容未变，不表示解析器没升级。

单文件/总读取体积、文件数量、目录深度与符号/导入数量沿用 `Limits`。Tree-sitter 额外采用每文件 0.5 秒软时间预算和最多 128000 个访问节点，通过原生进度回调与遍历检查停止工作；这不是实时调度保证。预算不足返回 partial。语法错误、无效 UTF-8 与超时都不会标为完整提取。

当前固定 Tree-sitter 版本是针对已知回调缺陷的兼容选择：旧版进度回调会发生原生崩溃，不能仅改为无回调字节解析而失去超时边界。实现使用已核实的 `(byte_offset, has_error)` 回调签名，并拒绝未经本实现验证的 runtime 版本。参考 [官方缺陷与复现](https://github.com/tree-sitter/py-tree-sitter/issues/511) 和 [官方 0.26.1 发布](https://github.com/tree-sitter/py-tree-sitter/releases/tag/v0.26.1)。

最新 partial 地图可以展示，但不会把未观测旧文件当已删除；SDK 单独保存 last-complete 基线。扫描路径继续拒绝秘密文件名、符号链接、FIFO 与非普通文件。文件名过滤不等于秘密内容审计，用户仍须控制显式传给模型的摘要或源码片段。

SDK 的增量、周期及手动全量静态扫描不会清空仍有效的模型认知。它按原分析预算比较区域的文件版本与请求投影，保留输入未变的局部摘要、真实 Task／Run 引用及原预算；变化、删除或未观测区域的认知失效，同时撤销受影响的全局区划。静态扫描不调用模型，也不重新读取或保存显式源码片段。后续显式语义分析继续使用同一 latest 地图中的有效缓存；`refresh=True` 仍表示显式重新分析。last-complete 基线始终只含确定性扫描结果，模型推断继续标为 `runtime_verified=false`。

## 验证

```bash
# 安装了 intelligence extra 的环境：实际官方 grammar，不是 mock AST。
python -m pytest tests/test_intelligence_parsers.py tests/test_intelligence.py -o addopts= -q

# Core 环境仍可运行：缺少语法包的原生 parser 用例明确 skip，不能算原生解析通过。
python -m pytest tests/test_intelligence.py -o addopts= -q

# 合成 Runtime 验证语义认知→静态扫描→再次显式分析的缓存／失效链，不调用模型。
python -m pytest tests/test_map_semantic_cache.py tests/test_intelligence_service.py -o addopts= -q
```

测试覆盖公开 `analyze()` 到物理文件、符号、文件依赖和区域依赖的消费链、增量缓存、依赖变化失效、语法错误、敏感路径与源代码不执行。没有真实模型调用，也不证明 Sub/Super 成本或任务成功率收益。

## 研究与取舍

- [Aider RepoMap](https://github.com/Aider-AI/aider/blob/main/aider/repomap.py)：参考符号/路径投影，不复制其实现或引入全量打包。
- [Repomix](https://github.com/yamadashy/repomix)：参考有界项目资料聚合，不将所有项目内容默认发给模型。
- [Serena](https://github.com/oraios/serena)：参考语义导航，不复制 GPL 应用实现或要求启动语言服务器。
- [py-tree-sitter](https://github.com/tree-sitter/py-tree-sitter)、[JavaScript grammar](https://github.com/tree-sitter/tree-sitter-javascript)、[TypeScript grammar](https://github.com/tree-sitter/tree-sitter-typescript)：直接使用 MIT 许可官方依赖与公开 API，不 vendoring parser 源码。
