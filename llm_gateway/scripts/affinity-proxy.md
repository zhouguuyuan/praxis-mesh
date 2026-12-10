# Antigravity 账号会话粘滞

## 作用

网关为 Gemini 和 Opus 请求发送其已有的会话 ID，代理把该会话绑定到 Google 账号；原账号仍可用时不随其他会话切换。账号失效或长时间不可用时才选其他账号，短于等于 120 秒的模型限流或账号冷却先等待；较长的缓存限流先对原账号复探一次，真实请求失败后才切换。绑定保存在本机私有 SQLite 数据库，代理重启后仍保留；请求正文和会话 ID 原文不存库。

网关现有的会话身份规则为 `x-session-id` 优先，否则使用 `metadata.user_id` 或请求前缀推导；没有唯一会话标识时，不同会话仍可能碰撞。启用之前没有账号级历史绑定，因此旧会话第一次进入此机制时只能绑定当时选择的账号，不能恢复之前未知的账号。绑定并不保证 Google 真实 prompt cache 一定命中。

## 使用和回滚

```bash
bash scripts/affinity-proxy.sh status
bash scripts/affinity-proxy.sh enable
bash scripts/affinity-proxy.sh update  # 换用本仓当前的补丁/选择逻辑；失败自动回滚
bash scripts/affinity-proxy.sh disable  # 恢复原代理；保留绑定数据库
```

`update` 从当前安装的 antigravity-claude-proxy 重新构建一份补丁副本，原子替换
systemd 覆盖配置并重启；失败时自动切回旧目录。旧版本目录保留，便于人工回滚。
**新会话分流**：没有旧绑定的会话按「剩余额度档位 → 活跃绑定数 → 最近使用」
选账号；已有绑定不因别的账号额度更高而搬家。这样不会再把所有新会话都压在
代理自带的全局 sticky 指针上（实测 5 个账号被打成 48/38/35/26/18，三个打空、
两个还剩 93%~100%）。

`enable` 从本机已安装的 antigravity-claude-proxy 2.9.1 构建独立副本，并通过 systemd 用户服务覆盖配置切换；不覆盖原安装。代理启动失败时自动回滚。需要网关两个 Antigravity provider 的 `x-gateway-session: "{session_id}"` 出站头；网关配置按 `staging/stage.sh` 验收和发布。此命令会重启代理，正在处理的请求可能中断。

版本不匹配或补丁定位失败：不要强行安装，先检查代理升级后的源码并更新测试。服务不可用：查看 `journalctl --user -u antigravity-claude-proxy.service`，必要时运行 `disable` 回滚。数据库默认位于 `~/.local/state/antigravity-affinity/`；不要将它当作总额度或缓存命中统计。

## 验证

```bash
node --disable-warning=ExperimentalWarning --test-force-exit --test tests/test_account_affinity.mjs tests/test_proxy_affinity_integration.mjs
.venv/bin/python -m pytest -q tests/test_smart_cc_candidate.py
```

测试覆盖会话隔离、重启持久性、短冷却等待、长冷却切换、流式和非流式处理器接线，以及网关两条渠道的出站会话头。真实推理仍需单独验证。
