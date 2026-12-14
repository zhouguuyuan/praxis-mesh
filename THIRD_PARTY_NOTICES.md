# Third-party components and licenses

PraxisMesh, formerly AgentOS, licenses its own source under the root [MIT License](LICENSE). This does not change the licenses or terms of third-party components, model weights, external services, trademarks or plugins.

## Dependencies retain their own licenses

This repository does not vendor SeatMux, existing Agent CLIs, embedding models or the referenced applications below. Python/npm dependencies are installed through their package managers and retain original copyright/license notices. The root MIT license does not relicense them.

| Component used directly | Integration | License/source |
| --- | --- | --- |
| React, React DOM | Web UI, versions pinned by package-lock.json | MIT; installed package LICENSE files |
| Radix Dialog | Accessible dialogs | MIT; @radix-ui/react-dialog package |
| TanStack Query | Frontend server state | MIT; @tanstack/react-query package |
| React Flow | Project structure graph | MIT; @xyflow/react package |
| xterm.js, Fit Addon | Terminal rendering/sizing | MIT; @xterm/xterm and @xterm/addon-fit packages |
| Lucide | Icons | ISC; lucide-react package |
| FastAPI | Optional HTTP/WebSocket adapter | MIT; [repository](https://github.com/fastapi/fastapi) |
| Uvicorn | Optional local ASGI service | BSD-3-Clause; [license](https://github.com/encode/uvicorn/blob/main/LICENSE.md) |
| ACP Python SDK | Optional official Agent protocol client | Apache-2.0; [license](https://github.com/agentclientprotocol/python-sdk/blob/main/LICENSE) |
| MCP Python SDK | Optional stdio tool interface | Installed 1.30.0 LICENSE was MIT; [repository](https://github.com/modelcontextprotocol/python-sdk). Other versions retain their bundled licenses. |
| Qdrant Client | Optional local vector index; no remote service required | Apache-2.0; [license](https://github.com/qdrant/qdrant-client/blob/master/LICENSE) |
| SentenceTransformers | Optional local embedding loader; no automatic weight downloads | Apache-2.0; [license](https://github.com/huggingface/sentence-transformers/blob/master/LICENSE) |
| FastEmbed | Optional `embeddings-onnx` local loader, not bundled with Core | Inspected 0.9.1: Apache-2.0 with LICENSE/NOTICE; [repository](https://github.com/qdrant/fastembed). Model-weight terms are separate. |
| ONNX | Local graph/external-weight path validation for `embeddings-onnx` | Inspected 1.23.2: Apache-2.0 with LICENSE/NOTICE; [repository](https://github.com/onnx/onnx). NOTICE retains referenced third-party copyrights/licenses. |
| ONNX Runtime | FastEmbed transitive local CPU runtime | Inspected 1.32.0: MIT, `onnxruntime/LICENSE` and `ThirdPartyNotices.txt`; [repository](https://github.com/microsoft/onnxruntime). Its main license does not relicense every bundled third-party component. |
| BAAI/bge-m3 weights | Optional user-obtained weights, not distributed here | [Model card](https://huggingface.co/BAAI/bge-m3) declares MIT. Preserve the selected version’s license, copyright and terms; the platform root MIT does not replace them. |

The added-version checks above were performed on **2026-12-10** against actual installed METADATA, LICENSE and NOTICE files. They do not guarantee licensing of future versions or every transitive dependency.

FastEmbed 0.9.1 NOTICE also lists Jina models under CC-BY-NC-4.0 and models subject to Gemma terms. This platform path explicitly loads local BGE-M3 only; it neither selects, downloads nor packages those models. A library’s Apache-2.0 license does not imply all supported weights permit unrestricted commercial use. Distributing optional runtime images/environments requires their actual LICENSE, NOTICE and ThirdPartyNotices texts, not only the root MIT or this summary.

Build/test tools, including Vite, TypeScript, Tailwind, Playwright, pytest, setuptools and packaging, retain their own licenses, as do transitive dependencies. The table is not a complete transitive inventory. Precompiled frontends, images and bundled environments must include actual packaged copyright/license texts.

`tools/prepare_web.py` gathers licenses/notices from the explicitly selected Web project’s locked installed runtime dependencies and Vite/esbuild/Rollup/Rolldown runtime helpers. It writes `_web/assets/third-party-licenses.txt`, distributed with wheels/sdists and available at the workbench’s same-origin `/assets/third-party-licenses.txt`. Missing required texts fail preparation rather than inventing licenses from SPDX labels. Preparation neither starts Node/downloads dependencies nor claims exhaustive legal review of future plugins/distribution methods.

The npm release `react-compiler-runtime@1.0.0` omits an independent LICENSE, while source headers explicitly reference the repository-root license. `apps/web/licenses/` preserves that [official text](https://raw.githubusercontent.com/facebook/react/5c15c1cd3442f28044217703b5625f98c40042ee/LICENSE) for npm gitHead `5c15c1cd3442f28044217703b5625f98c40042ee`, with version/provenance notes. Preparation uses this text only for that exact package/version. Other missing texts or version changes still fail; SPDX labels do not establish authorization.

## Design references

These application implementations were not copied:

- [Aider Repository Map](https://github.com/Aider-AI/aider): symbols, dependencies and budgeted maps.
- [Repomix](https://github.com/yamadashy/repomix): ignore rules and bounded project projections.
- [Serena](https://github.com/oraios/serena): GPL-3.0-or-later application, MIT SolidLSP. Only public design was referenced; no GPL application implementation was copied.
- [Tree-sitter](https://github.com/tree-sitter/py-tree-sitter): cross-language parser candidate; actual installed-version licensing applies when used.
- Git, OpenSSH, Docker and native Agent CLIs: called through installed commands/public interfaces, without copying executables into this repository.

Historical generic AgentOS and independent llm_gateway source was allowlist-migrated from the user’s own installation. Business instances, credentials, downloaded third-party trees and old Git history were excluded. Directory migration did not remove genuine third-party attribution. New external code requires recorded provenance, original license and modifications; unknown-origin/incompatible code cannot be relabeled MIT.

The root MIT choice is explicit. Names/trademarks, external model-service terms and future plugin safety/licensing remain separate considerations. This notice does not claim legal review of every version or downstream distribution scenario.
