# 来源与第三方许可

MachinePilot 自有代码（包括迁入的 T-C/T-G 自有集成代码）采用根目录 [MIT License](LICENSE)。第三方组件保留自己的版权和许可，不因本项目使用 MIT 而改变。

## Baton：Apache-2.0

- 上游：https://github.com/wiloon/baton
- 固定上游提交：`9a1c299effea05dd6368bc2ad3a98fed6ce0e1f2`。
- 导入目录：`src/machinepilot/plugins/smart_git/vendor/baton/`，包括生产 Python 包、必要脚本/提示词及配置范例；不包含上游 Git 历史、虚拟环境和运行数据。
- 原版权：Copyright 2026 Wang Yue。完整 [Apache-2.0 LICENSE](src/machinepilot/plugins/smart_git/vendor/baton/LICENSE) 和 [NOTICE](src/machinepilot/plugins/smart_git/vendor/baton/NOTICE) 随源码及安装包保留。
- 本地修改来源记录：[baton-local.patch](src/machinepilot/plugins/smart_git/patches/baton-local.patch)。修改涉及本机维护模式、执行隔离、预算、冻结和严格合并；迁入后另适配 MachinePilot 隐私保护路径、配置、模板和运行时入口。修改的第三方源码含相应修改告知；补丁是来源记录，不是安装时要执行的步骤。

## 已打包的前端代码

| 组件 | 上游 | 许可全文 |
| --- | --- | --- |
| React、React DOM、Scheduler | https://github.com/facebook/react | MIT；共同版权与全文见 [licenses/react.txt](licenses/react.txt) |
| Lucide React 图标 | https://github.com/lucide-icons/lucide | ISC；其中源自 Feather 的图标为 MIT，原名单、版权及两份全文见 [licenses/lucide.txt](licenses/lucide.txt) |

另外，Radix UI 及其传递依赖等生产依赖的完整许可集中保留在 [licenses/frontend-dependencies.txt](licenses/frontend-dependencies.txt)，包括 tslib 的 0BSD。该副本由 `python3 -I frontend/collect-licenses.py` 从 lockfile 对应的已安装依赖生成。`react-remove-scroll-bar@2.3.8` 的发布包未附 LICENSE 文件，npm 元数据对应的上游固定提交也返回 404；副本明确标注其 package.json/README 的 MIT 声明、原作者及标准 MIT 授权全文，不伪称获取了缺失的上游文件。

版本以 `frontend/package-lock.json` 为准。Vite 生成的生产 JS 保留许可注释；完整许可另随分发包交付。更新前端依赖后应核对上表与许可副本，不能仅凭包名推断许可。

其他 Python/前端依赖通过各自包管理器安装，许可随对应上游分发；本项目不把这些依赖重新授权为 MIT。由于 wheel 同时包含 MIT 项目代码、Apache-2.0 Baton 与 ISC 图标，其分发元数据准确声明为 `MIT AND Apache-2.0 AND ISC AND 0BSD`，这不是要求将 MachinePilot 自有代码改用其他许可证。
