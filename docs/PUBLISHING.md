# PraxisMesh 公开仓准备

产品名称为 **PraxisMesh**，GitHub 目标仓库为 [`zhouguuyuan/praxis-mesh`](https://github.com/zhouguuyuan/praxis-mesh)。自有源码采用根目录 [MIT License](../LICENSE)；第三方组件仍按 [第三方声明](../THIRD_PARTY_NOTICES.md) 保留原有版权与许可。本页区分源码准备、公开上传和发行，不把其中一项当成另外两项的成功证明。

## 已落实的名称与兼容边界

| 层面 | 当前选择 |
| --- | --- |
| 产品／文档 | PraxisMesh |
| GitHub 目标仓库名 | `praxis-mesh` |
| 本地 `origin` | `git@github.com:zhouguuyuan/praxis-mesh.git` |
| 安装后品牌 CLI | `praxismesh` |
| Python import／唯一 CLI | `praxismesh`；旧平台 `agentos` 导入与命令已移除 |
| Python distribution | `praxismesh`，不是指向旧包的品牌别名 |
| 数据目录／环境变量 | `PRAXISMESH_DATA_HOME` 或 XDG 默认 `praxismesh/`；旧数据和生产实例不自动搬迁 |

活跃 checkout 的目录名可以仍是 `AgentOS`；它不是产品名称或 GitHub 仓库名。不要为了改目录名移动其他会话正在使用的源码，或重命名已经部署的数据目录。以后新 clone 可自然使用 `praxis-mesh/`。

2026-12-10，准备阶段的 GitHub 查询无法解析旧 `zhouguuyuan/AgentOS`，目标新仓库最初返回 `404`；该结果没有被当作远端更名成功。随后维护者明确授权创建并推送 MIT 公开开发仓，GitHub 实际创建成功：[zhouguuyuan/praxis-mesh](https://github.com/zhouguuyuan/praxis-mesh)。这是新仓创建，不是对不可访问旧仓库的远端重命名。源码上传、默认分支与 CI 各自以实际 GitHub 结果为准；此次不发布包索引、不迁移生产。

## 一条离线检查入口

在完整源码仓库根目录运行：

```bash
python3 -I tools/check_public_source.py --history
```

工具只依赖 Python 与 Git，检查：

- 当前工作树已跟踪及未被忽略的候选文件，包括尚未提交的新模块；不会把 ignored 的本机状态加入候选。
- 本地全部 refs 可达提交中的文件路径和唯一 blob，而非只检查最新版本；浅克隆拒绝历史验收。
- 常见 GitHub／Provider／AWS 密钥形态、私钥头、带凭据 URL，以及明确的部署、账号、状态库和本机配置路径。
- 符号链接、外部 gitlink 或超出有界扫描预算的文件会阻塞，不沿链接读入安装实例，也不把未扫描内容报告为通过。

输出只包含命中位置、规则和统计，不打印匹配到的密钥，不联网，不执行项目代码，不暂存、删除、提交或上传任何内容。退出码 `0` 表示上述范围通过；`1` 表示发现需处理的候选，`2` 表示扫描未完成。三个确切的本机合成 URL 只在指定测试目录中允许，密钥检测不整体豁免测试文件。

**这是有界的预检，不是完整秘密检测、业务数据识别或许可法律审计。** 未匹配的任意凭据、个人信息、提交作者信息、业务事实及服务条款仍需按公开范围检查；没有安装独立秘密扫描器时不得声称已做其验收。历史中的真实秘密不能只靠删除当前文件或增加 `.gitignore` 修复：先撤销凭据，再由维护者单独决定历史处理，不自动重写或丢弃用户 Git 历史。

GitHub CI 的首个 job 使用完整 checkout 执行同一入口，随后运行其独立测试。检查不会取得生产凭据或启动真实模型；CI 配置存在不代表已在 GitHub 运行成功。CI 在提交上传后才执行，不能收回已经公开的秘密，因此不能替代上传前的本地检查，也不等于已启用 GitHub 服务端 push protection。

## 项目整理原则

- 公开源码包括 `praxismesh/`、`apps/web/`、测试、文档及 `praxismesh/plugins/index.json` 市场索引；[orchestra](../packages/orchestra/) 和 [machinepilot](../packages/machinepilot/) 源码同仓发布，各自保留许可证、依赖声明和独立 wheel。新平台不依赖旧框架，不导出旧平台包／命令，也不自动接管安装实例或用户成果。
- 不加入 live/candidate provider 配置、认证文件、模型权重、会话、账本、运行日志、业务数据、下载的第三方源码树、构建产物或本机环境。
- `.gitignore` 只限制未来默认添加，不会移除已经跟踪的秘密。任何被忽略但已跟踪的文件仍需检查。
- 保留所有未提交代码、用户成果与真实版权。不用 `git clean`、`reset --hard`、重新建仓或一键 `git add -A` 代替公开范围判断。
- 工作台由源码构建。预编译 Web、wheel、sdist 或镜像必须保留实际捆绑依赖的 LICENSE／NOTICE；根 MIT 不重新授权第三方库、权重或外部服务。
- 本版本仍为开发版。合成 Runtime、单元测试或本机进程测试不能证明真实模型质量、生产兼容或全部目标架构已完成。

## 发布前的本地验证

先测量现场资源，重作业串行运行；测试每批最多三个文件。与公开准备直接相关的一批为：

```bash
python3 -m pytest tests/test_public_source.py tests/test_web_assets_package.py -q
```

其他模块沿用各自已经有效的针对性结果，只在相关源码改变或实际失败时重开验证。Ruff 或其他工具缺失时记录未运行，不伪造绿色结果。

## GitHub Actions 发行构建（仅可下载产物）

[`.github/workflows/build.yml`](../.github/workflows/build.yml) 从源码构建包含工作台的 wheel 与 sdist，然后上传 `dist/*` 供 GitHub Actions 下载。Node 版本按 `apps/web/package.json` 与 lock 文件的最低要求固定为 `22.12.0`；构建顺序不可省略：

```bash
npm --prefix apps/web ci
npm --prefix apps/web run build
python3 -I tools/prepare_web.py --dist apps/web/dist --package-root praxismesh
python -m build
```

`prepare_web.py` 将已完成的 `apps/web/dist` 复制为 `praxismesh/_web/`，并保留第三方许可证；`_web/` 是构建中间产物，不提交 Git。工作流在 checkout 外的独立虚拟环境中安装 wheel，既保留 CLI 隔离检查，也用 `importlib.resources` 实际确认安装包包含 `_web/index.html` 与至少一个 `assets` 文件，不以 grep 源码代替验收。

当前版本仍是 `Development Status :: 3 - Alpha`：工作台随包存在只证明发行构建和静态资源打包，不证明真实模型质量、生产兼容、全部目标平台或正式发布准备。该工作流只生成可下载资产，不发布 PyPI／GitHub Release，不部署服务；这些动作及生产授权仍需维护者另行决定。

## 从准备到真正公开

下面每一步都需要自己的真实结果，不能由修改 origin 推断已经完成：

1. 收敛并行修改，明确这一版要发布的源码。检查 staged diff、未跟踪文件和历史，确认没有秘密、业务数据及来源不明代码，保留真实人类作者信息。
2. 对选定内容完成针对性测试并提交；本页不授权自动提交所有当前改动或覆盖别人进行中的工作。
3. 维护者明确同意公开后，核对 GitHub 当前账号及 `praxis-mesh` 的实际远端状态。若旧仓库真实存在且有管理权，可原地更名以保留 Issues／Stars／历史；若不可访问，先查明，不能假装已经更名。
4. 明确创建公开仓或改变可见性后，再上传经检查的提交；默认分支、实际公开可访问性与 CI 结果分别验证。不要把 GitHub 服务端错误改写成成功。
5. GitHub 源码公开与 GitHub Release、PyPI／npm 发布、域名购买和生产迁移是不同动作，后者不随此次准备自动执行。

MIT 授权已经选定；真正公开前仍须尊重源文件原有许可、第三方版权、用户资料和原生权限。公开的内容可能被缓存或克隆，之后删除不能保证收回。

## 研究依据

- [GitHub：Licensing a repository](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository)：在根目录保留标准 MIT 正文；第三方说明另置，不把 README 标签当作授权。
- [GitHub：Renaming a repository](https://docs.github.com/en/repositories/creating-and-managing-repositories/renaming-a-repository)：真实远端更名与本地 `remote set-url` 是不同动作；旧链接重定向不能替代本地地址同步。
- [GitHub OSPO：Releasing an Open Source Project](https://github.com/github/github-ospo/blob/main/policies/releasing.md)：参考源码、敏感资料、许可及贡献指南的整理项，不照搬其公司内部审批或另建形式化发布流程。
