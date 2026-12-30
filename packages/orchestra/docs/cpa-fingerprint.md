# CPA 账号指纹隔离

Orchestra 在后台官方额度刷新后检查本机 CPA 的 `codex` 组。它不修改 CPA 凭据、全局优先级或共享额度账本；直接调用 CPA 不经过这层路由策略。

## 启用

1. 在专用 venv 中安装 `lmfpd==0.4.0`，准备 [Dubias](https://github.com/Ikaleio/dubias) 的可信本地 `lmfpd-data.bin`。探针只使用本地库，不自动更新。解释器和库均使用服务账号可读的绝对路径。
2. 在候选配置中，保留原有 `gpt-6-luna`。复制其 provider，使用独立 provider ID、cache domain，模型只声明 `gpt-5.6-luna`。共享原有本机 CPA 地址、推理密钥环境变量、`codex` 账号发现、`plan` 账本和 `cpa_management` 采集。新增指向该 provider 的执行目标 `cpa-luna-56`，只加入 `agentos-subordinate`，不改 Super。启用后专用目标自动排在普通 CPA Luna 前，不依赖手排。
3. 合并下列设置（路径为示例）：

```yaml
settings:
  cpa_fingerprint:
    enabled: true
    python: /opt/fingerprint/venv/bin/python
    bank: /opt/fingerprint/lmfpd-data.bin
    sub_target: cpa-luna-56
```

按[本机发布流程](local-entry.md)检查候选。确认 `/admin/deployment` 的 `runtime.restart_safe` 为 `true` 后运行 `orchestra publish --no-client-settings`。不要中断活跃会话。回滚时将发布备份作为候选再发布；若彻底关闭策略，须同时移除专用目标和 provider，否则它将成为普通共享目标。关闭策略意味着停止隔离，不要删除状态文件。

## 池优先级

可选顶层配置，目标 ID 必须属于对应的 `model_pools` 池。以下示例把 `claude-pro`（Opus 5.6）仅放在 Super，Sub 只用两条 CPA Luna。已有 Super 池应保留其余成员。

```yaml
model_pools:
  agentos-superior: [claude-pro]
  agentos-subordinate: [cpa-luna-56, cpa-luna]
model_pool_priorities:
  agentos-subordinate:
    cpa-luna: 100
    cpa-luna-56: 100
```

整数越大越先尝试，省略为 0，同分保留成员顺序。排序后，指纹策略只在 Sub 的 CPA Luna 位置之间调整顺序：专用目标始终占第一个 Luna 位置，普通 Luna 按原优先级依次后移。没有可用受限账号时跳过专用目标。不会抢占健康的原生会话，也不改变显式指定的目标、账号隔离或付费准入。

发布后用 `orchestra sub --harness pi --host-channel gateway --sub-only --dispatch-plan` 查看 `pool_priority` 配置值和最终 `order`，用 `/admin/sub-admission` 查看实时准入。移除 `model_pool_priorities` 可恢复手排，已启用的指纹优先规则仍保留。

## 触发、开销与验收

- 普通健康账号启动时不触发。先观察到明确 300 分钟窗口已用 100%，再取得更新、完整、未过期且所有窗口低于准入上限的官方读数，才领取一次检测。重置时间仅用于安排刷新，过期推算的 0% 不算恢复。`POST /admin/quota/refresh` 本身不发起推理。
- 已隔离账号（含旧版隔离）即使没用完额度也会复检：距上轮领取满 5 小时后，在后台刷新取得合格官方读数时检测一次。旧记录从上次完成时间算，无历史时间则首次合格时检测。已耗尽的账号仍须等真实恢复；同一次恢复不叠加定时复检。普通账号不做定时复检。
- 每次只检测一轮，并行发 3 次 `prefix/gpt-6.3-astra` Responses 请求，消耗该账号推理额度，不切模型。取得 3 份有效样本、评分为 `scored` 且以 ≥ 0.95 的概率命中 `gpt-5.6-luna` 时立即隔离，不复测。概率是参考库内分类置信度，不是上游模型身份证明。
- `GET /admin/cpa-fingerprint` 查看 `running`、`accounts` 的 `restricted` 和 `last_probe`。`inconclusive` 表示证据不足，`error` 请检查探针环境、库和本机 CPA 可用性；`interrupted` 表示已领取但尚无终态。领取先写入账本同目录的 `cpa-fingerprint-state.json`，中断不重发同一事件。隔离账号连续两轮以相同样本和置信度标准命中 `gpt-6.3-astra` 才恢复。首轮 `astra_streak=1` 跨重启保留，旧版 `last_probe=astra` 单独不计。下一轮中断、出错、结果不确定或命中 Luna 都清零并保留隔离。第二次连续命中后 `restricted=false`，清除 `source` 和计数，后续选路回到普通池，仍受额度与冷却限制。不要手工填写额度边沿或计数。
- `GET /admin/quota` 的 `account_pools` 应显示受限账号只在 5.6 专用池，两条 Astra 和普通 6 Luna 均不包含它们。`GET /admin/sub-admission` 检查顺序；专用池无可用账号时跳过。优先级只调整两个 CPA Luna 目标，不抢占原有更高优先级的非 CPA 目标。
- 可复现回归（不消费额度）：`python -m pytest -q tests/test_cpa_fingerprint.py tests/test_cpa_live_recovery.py tests/test_cpa_account_aggregation.py`。生产恢复验收须观察同一账号两轮通过后从专用池返回普通池，不能用手动改状态替代。
