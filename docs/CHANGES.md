# 只读代码变更

工作台“代码变更”页读取当前已登记 Workspace 的 Git 状态和单文件差异，不把整个工作树改动归因于某个 Task、Run 或模型。

## 使用与范围

1. 在工作台选择工作空间，再打开“代码变更”。默认只列已跟踪文件，已暂存与未暂存状态分列说明。
2. 点击文件，查看**当前工作文件原始内容相对 HEAD** 的差异。比较包含当前内容中的已暂存变更，不是 `git diff` 的“仅未暂存”语义；暂存区内容与工作文件不同，也不会把暂存版本冒充当前文件。
3. 文件状态可能已变化，使用“刷新代码变更”重新读取。这里只读，不暂存、提交、推送、初始化仓库或改写用户 index／HEAD／工作文件。

未跟踪文件与目录**未枚举**。空列表只表示已跟踪文件没有观测到变更，不能宣称整个空间 clean。非 Git 空间／缺 Git／读取失败分别明确报告，不使用空白成功占位。

## 安全与缺失状态

API 继续要求本机 Bearer token、固定 Workspace 根与 Origin 检查；不接收命令、可执行路径、任意仓库路径或 ref。文件只能按受限相对路径读取，`.git`、根外路径、符号链接逃逸和疑似私钥等由同一 Git 服务拒绝。只读服务禁用外部过滤器，不运行仓库的 `diff`／`textconv`／`clean` 或隐式拉取；见 [Git 服务](GIT.md)。这不是同一 Unix 用户恶意进程的 OS 沙箱。

状态列表最多展示 500 个文件；更多记录显式标为截断。单文件沿用服务预算：1 MiB 文件上限、4000 总行数、64 KiB patch 上限。二进制不显示正文，超行预算可能不提供 patch；这些情况都不代表没有变更。截断文本不得作为完整文件或完整目标验收证据。页面不将源码当 HTML 执行，不加载远程编辑器或上传项目内容。

## 验证

定向 API 测试：`python -m pytest tests/test_changes_api.py -q`（需要 `api,dev` extras 与宿主 Git）。浏览器测试：在 `apps/web` 执行 `npx playwright test tests/changes.spec.ts --reporter=line`，复用本仓独立 API 夹具；只在临时仓库创建合成提交、验证实际 HTTP／浏览器消费和 index／HEAD 保持，不操作用户仓库或调用模型。

页面随 Web 构建打包；停止使用只需切换其他页，无需删除记忆、任务或 Git 历史。

## 参考与实现选择

- [OpenHands 文件差异视图](https://github.com/OpenHands/OpenHands/blob/4a8cabc5/src/components/features/diff-viewer/file-diff-viewer.tsx)：参考文件状态与按需预览的交互模式；没有复制组件、编辑器或代码。
- [OpenHands Files/Changes 行为说明](https://github.com/OpenHands/OpenHands/blob/main/.agents/skills/verify-openhands/references/feature-map/F08-workspace-files-and-changes.md)：参考二进制／不可展示／加载失败分别解释的方式。

复用本项目 React、认证请求和现有明暗主题；只读有界文本预览不需要 Monaco、编辑能力、历史浏览或新的依赖。
