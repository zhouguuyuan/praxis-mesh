# 来源与第三方许可

## 内置清理和 Git 集成

`src/machinepilot/plugins/smart_clean/` 与 `smart_git/integration/` 由本机已经完成的 T-C / T-G 项目迁入；迁移复用成熟业务逻辑，不包含原私有策略、运行状态、模型凭据或旧虚拟环境。平台路径、启动命令、unit 命名、隐私保护路径与包装入口在本项目中适配。

## Baton

- 来源：https://github.com/wiloon/baton
- 固定上游提交：`9a1c299effea05dd6368bc2ad3a98fed6ce0e1f2`
- 上游许可：Apache License 2.0；保留于 `src/machinepilot/plugins/smart_git/vendor/baton/LICENSE`，同目录 `NOTICE` 保留上游版权声明。
- 导入范围：生产 Python 包 `baton/`、必要 `bin/` 脚本和提示词、`config.example.toml`；不含上游 `.git`、缓存与测试运行环境。
- 原 T-G 本地补丁保留于 `src/machinepilot/plugins/smart_git/patches/baton-local.patch`，包含本机维护模式、安全执行、预算/权限与严格合并等适配。该补丁是导入时的来源记录，不是当前安装树需要运行的步骤。
- MachinePilot 后续适配：`baton/local.py` 的本机隐私保护路径增加平台配置目录；集成配置、模板、验证 hook 及运行时入口改由平台布局生成。上游源码保留原版权与许可信息。

Baton 的 Apache-2.0 不自动为整个 MachinePilot 或原 T-C/T-G 自有代码选择开源许可证。本项目尚未选择整体开源许可证；上传至私有源码仓库不代表授予开源许可。公开开源前需要项目所有者明确选择整体许可，并检查第三方通知义务。
