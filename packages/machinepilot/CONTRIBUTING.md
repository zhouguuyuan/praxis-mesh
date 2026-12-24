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

控制台故障隔离、刷新竞态和计划安全的单批回归（同样要求全新隔离配置）：

```bash
MACH_TEST_HOME="$PWD/.work/e2e" MACH_TEST_URL=http://127.0.0.1:18787 \
  npm --prefix frontend run test:e2e -- e2e/onboarding.spec.ts \
  e2e/partial-failure.spec.ts e2e/resource-safety.spec.ts
```

向导 Schema 竞态、路径授权、会话手动重试及浏览器指数溢出拒绝使用 `e2e/interaction-reliability.spec.ts`；YAML 编码、大小、别名展开和错误恢复使用 `tests/test_platform_configuration.py`；Runtime/provider 读写校验、凭据引用边界及 API/CLI 修复使用 `tests/test_platform_runtime_configuration.py`；调度配置校验使用 `tests/test_platform_schedule_validation.py`，向导内纠错使用 `e2e/schedule-validation.spec.ts`；资源名称及配置文件 id 一致性使用 `tests/test_platform_resource_identity.py`。按改动范围选择，不必重复运行未受影响的用例。

平台 extras 缺失与基础 CLI 兼容性使用 `tests/test_platform_optional_dependencies.py`；它在独立子进程中模拟缺少模块，不卸载开发环境的依赖。设置读写契约、API/CLI 修复及校验错误脱敏使用 `tests/test_platform_settings_configuration.py`；`e2e/partial-failure.spec.ts` 还覆盖真实设置文件损坏后的页面隔离与恢复，结束时还原测试配置。

慢接口不阻断其他页面、插件列表前置条件、旧读取取消及总览轮询竞态使用 `e2e/refresh-progress.spec.ts`；用例通过受控延迟和浏览器时钟验证，不需要付费模型或人为等待轮询周期。

严格 JSON、YAML 发布前校验、失败不覆盖及 ASCII locale 下的 UTF-8 写入使用 `tests/test_json_contract.py`；领域引擎异常的持久化状态、Future 传播及登记清理使用 `tests/test_platform_engine_errors.py`。这些故障由临时文件或替身引擎产生，不调用真实领域任务。

历史 CLI 的 `runs` 兼容字段、混合历史及 CLI/API 各自条数边界使用 `tests/test_platform_history_cli.py`；普通清理的原始 CLI 链路使用 `tests/test_core_clean.py::test_cli_complete_clean_flow`。

未分类 HTTP 异常的脱敏 JSON、安全响应头、故障隔离及现有状态码契约使用 `tests/test_platform_http_errors.py`；非 JSON / 空错误响应的浏览器展示与刷新恢复使用 `e2e/http-errors.spec.ts`。

## 改动约束

- 使用临时目录与明确 `--home`；不要修改贡献者真实策略、业务目录、认证或 systemd 服务。
- 新资源默认禁用；不要绕过路径/身份检查、沙箱、冻结、预算或发布 SHA 门禁。
- 测试不得调用真实付费模型或对外发布。需要真实环境验证时明确列出未验证范围。
- 失败、部分执行、unknown 与取消必须如实表达；取消不是撤销。
- 保留上游版权、LICENSE/NOTICE；修改第三方文件时加修改告知。
- PR 写清用户可见变化、复现/验证命令、结果与限制。不提交 `.env`、运行状态、日志、私人路径或模型认证。

提交贡献表示你有权提供这些内容，并同意自有贡献按项目 MIT 许可发布；第三方内容仍须遵守原许可。本项目没有额外 CLA 或要求手工签署的发布流程。
