# 控制台部署与真实场景

MachinePilot 管理宿主资源，不是通用云端多租户服务。仅监听 loopback；保留原生权限、资源预览/执行授权、bubblewrap 隔离和现役业务 timer 的唯一调度 owner。

| 场景 | 推荐入口 | 约束 |
| --- | --- | --- |
| Linux 桌面 | 源码/wheel 安装 → `mach console install` | 只切换 Web unit，不变更业务 timers |
| SSH 无头 | 同上，SSH -L 访问 | 不公网反代管理面；linger 必须显式启用 |
| 无 systemd / WSL / CI | `mach --home /absolute/fixture serve --port 18787 --no-scheduler` | 前台持有，隔离数据；namespace 必须可用 |
| 多实例 | 各用不同 `--home` 与 `--port` 的前台进程 | 只支持一份宿主常驻控制台；不让测试实例接管现役 unit |

## 安装与首次检查

需要 Linux、Python 3.12+、bubblewrap 和允许的非特权 namespace。生产静态前端随 wheel/源码提供，运行不需要 Node。源码安装：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[platform]'
# 首次先在隔离 home 查看，不启用任何业务资源
.venv/bin/mach --home "$PWD/.work/demo" serve --port 18787 --no-scheduler
# 另一终端
.venv/bin/mach --home "$PWD/.work/demo" console doctor --port 18787
```

浏览器打开 `http://127.0.0.1:18787/`；“设置 → 部署与诊断”报告运行/安装版本、目录、服务、未知的 namespace 验证和维护命令。doctor 只检查环境与真实 HTTP 实例身份，发现 bwrap 不等于已证明 namespace 可用；仍按 README 验证隔离能力，绝不降低 sandbox。

确认希望切换宿主 Web 后，结束在途平台任务并执行 `mach console install --port 8787`。现有 `deployment.py` 是唯一 unit producer：验证自有 unit、保存旧入口、通过真实 HTTP 后才成功；失败恢复原入口。外部/漂移 unit 不覆盖。隔离 `--home` 明确拒绝安装真实 user unit，不删除这一保护。原生运行失败时不自动改用 root/system 级 unit。

## SSH 与没有 user manager 的系统

```sh
# 在本地电脑执行，端口应来自 console doctor
ssh -N -L 18787:127.0.0.1:8787 user@server
# 本地浏览器访问 http://127.0.0.1:18787/
```

如需无人登录也常驻，操作者明确运行 `loginctl enable-linger "$USER"`；可能需要管理员许可，不自动 sudo。服务的 PATH 不是交互 shell，原 unit 固定已知工具目录；其他工具缺失应修正正规安装/路径，不给服务无限环境或权限。

没有 systemd 时由终端或已有 supervisor 持有 `serve`；SIGTERM 触发优雅关闭。多实例分离 home、port；不要同一状态目录并发运行两个调度 owner。CI 用 `--no-scheduler` 和临时 home，不读取宿主资源。Docker 默认不推荐：容器看不到完整宿主资源，随意挂载 HOME、Docker socket 或特权运行会改变安全边界，不能声称等价部署。

## 升级、回退与卸载

1. 结束在途任务，保存当前版本/源码 revision，离线备份配置、状态 SQLite（包括 WAL）与成果目录。不拷贝“运行中的裸 SQLite 主文件”来冒充完整备份。
2. 停止受影响的 Web/daemon；不停止 Clean/Git 等业务 timer 作为源码升级副作用。
3. 源码干净后 fast-forward 并按原 venv 重装；wheel 用可信新 wheel 替换；uv tool 沿用原安装来源。前端改动须在发布构建中重新生成静态资源，不能只提交 React 源码。
4. 仅重启 `mach-clean-web.service`，再 doctor 和设置页检查。相同包版本不证明重装代码已载入。
5. 代码回退使用保存的旧 wheel/commit；数据库降级不自动执行。切换统一控制台前的旧 Web 则用 `mach console rollback`，它会验证保存的 unit/配置未漂移、无在途任务，并恢复原入口，不触碰业务 timer。

卸载分开处理：先 console rollback 撤销本次自有 Web 切换，再按原渠道卸载程序。rollback 可能恢复仍在使用此程序的旧 Clean Web，**不能未检查就删除解释器**。配置、资源、SQLite、隔离目录和用户成果都保留；是否退役原有业务引擎属于另外的明确操作，不能顺手删除 timers 或数据。

| 故障 | 下一步 |
| --- | --- |
| doctor HTTP 失败/目录不匹配 | 检查端口和 home；不停止未知进程 |
| 缺少 bwrap 或 namespace 被系统拒绝 | 安装/恢复正规隔离能力，不能禁用 sandbox |
| systemd --user 不可用 | 前台 serve；检查 user bus，不自动 sudo |
| console 已安装 | 使用已有服务；需要回退时显式 rollback，不覆盖回退点 |
| unit/配置漂移 | 核对用户修改，不强制覆盖 |

[Orchestra](https://github.com/zhouguuyuan/orchestra)、[SeatMux](https://github.com/zhouguuyuan/SeatMux) 和 [PraxisMesh](https://github.com/zhouguuyuan/praxis-mesh) 都是可选外部集成，不是维护宿主所必需的完整套件。

参考 [systemd.service](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html) 的 ExecStart 转义、[systemd/User](https://wiki.archlinux.org/title/Systemd/User) 的用户服务与 linger 语义；扩展现有 producer，没有引入并行部署框架。
