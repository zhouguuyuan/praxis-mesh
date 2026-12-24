# 参与贡献

欢迎提交可复现的问题、文档改进和有针对性的修复。先阅读 [README](README.md)、[插件与 SDK](docs/platform.md)及[安全报告说明](SECURITY.md)。较大的行为或接口变更请先开 Issue 说明使用场景。

## 开发环境

```bash
python3 -m venv .venv
.venv/bin/python -m pip install '.[platform,models,dev]'
# 仅开发前端需要 Node.js（本项目已在 Node 22 验证）
npm --prefix frontend ci
python3 -I frontend/collect-licenses.py
npm --prefix frontend run build
```

前端构建输出到 Python 包内的 `static/`；不要手工修改生成 JS/CSS。更新依赖时保留 lockfile，并同步核对 [第三方许可](THIRD_PARTY.md)；React 系列共享的许可副本来自 `frontend/node_modules/react/LICENSE`，Lucide 的完整副本来自 `frontend/node_modules/lucide-react/LICENSE`。

## 针对性测试

```bash
.venv/bin/python -m pytest tests/test_platform_core.py tests/test_platform_api.py \
  --basetemp="$(mktemp -d /tmp/mach-tests.XXXXXX)/cases"
```

每批最多三个测试文件，按修改范围选择；不要运行上游并行全套来代替定位。成熟 Git 部分需要独立 Python 3.15，具体用法见[兼容引擎验证](docs/legacy.md#针对性验证)。

浏览器测试使用生产构建和独立配置：

```bash
# 终端一；选择没有被其他服务占用的回环端口
.venv/bin/mach --home "$PWD/.work/e2e" serve --port 18787 --no-scheduler
# 终端二；先按需安装 Playwright Chromium
npm --prefix frontend exec -- playwright install chromium
MACH_TEST_HOME="$PWD/.work/e2e" MACH_TEST_URL=http://127.0.0.1:18787 \
  npm --prefix frontend run test:e2e -- e2e/onboarding.spec.ts
```

首次用例要求配置目录没有资源。测试会核对后端 `config` 路径；不要把测试指向现役控制台。完整旧浏览器用例另有专用 fixture 输入，不能把缺失 fixture 的失败隐藏为成功。

## 改动约束

- 使用临时目录与明确 `--home`；不要修改贡献者真实策略、业务目录、认证或 systemd 服务。
- 新资源默认禁用；不要绕过路径/身份检查、沙箱、冻结、预算或发布 SHA 门禁。
- 测试不得调用真实付费模型或对外发布。需要真实环境验证时明确列出未验证范围。
- 失败、部分执行、unknown 与取消必须如实表达；取消不是撤销。
- 保留上游版权、LICENSE/NOTICE；修改第三方文件时加修改告知。
- PR 写清用户可见变化、复现/验证命令、结果与限制。不提交 `.env`、运行状态、日志、私人路径或模型认证。

提交贡献表示你有权提供这些内容，并同意自有贡献按项目 MIT 许可发布；第三方内容仍须遵守原许可。本项目没有额外 CLA 或要求手工签署的发布流程。
