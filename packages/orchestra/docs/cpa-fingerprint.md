# CPA 账号指纹隔离

Orchestra 在后台官方额度刷新后检查本机 CPA 的 `codex` 组。它不修改 CPA 凭据、全局优先级或共享额度账本；直接调用 CPA 不经过这层路由策略。

## 启用

1. 在专用 venv 中安装 `lmfpd==0.4.0`，准备 [Dubias](https://github.com/Ikaleio/dubias) 的可信本地 `lmfpd-data.bin`。探针只使用本地库，不自动更新。解释器和库均使用服务账号可读的绝对路径。
2. 在候选配置中，保留原有 `gpt-6-luna`。复制其 provider，使用独立 provider ID、cache domain，模型只声明 `gpt-5.6-luna`。共享原有本机 CPA 地址、推理密钥环境变量、`codex` 账号发现、`plan` 账本和 `cpa_management` 采集。新增指向该 provider 的执行目标 `cpa-luna-56`，只加入 `agentos-subordinate`，排在 `cpa-luna` 前，不改 Super。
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

## 触发、开销与验收

- 启动时的健康账号不触发。先观察到明确 300 分钟窗口已用 100%，再取得更新、完整、未过期且所有窗口低于准入上限的官方读数，才领取一次检测。重置时间仅用于安排刷新，过期推算的 0% 不算恢复。`POST /admin/quota/refresh` 本身不发起推理。
- 每次恢复只检测一轮，并行发 3 次 `prefix/gpt-6.3-astra` Responses 请求，消耗该账号推理额度，不切模型。取得 3 份有效样本、评分为 `scored` 且以 ≥ 0.95 的概率命中 `gpt-5.6-luna` 时立即隔离，不复测。概率是参考库内分类置信度，不是上游模型身份证明。
- `GET /admin/cpa-fingerprint` 查看 `running`、`accounts` 的 `restricted` 和 `last_probe`。`inconclusive` 表示证据不足，`error` 请检查探针环境、库和本机 CPA 可用性；`interrupted` 表示已领取但尚无终态。领取先写入账本同目录的 `cpa-fingerprint-state.json`，中断不重发同一事件。既有隔离不因检测失败或单轮 Astra 结果自动解除。不要手工填写额度边沿。
- `GET /admin/quota` 的 `account_pools` 应显示受限账号只在 5.6 专用池，两条 Astra 和普通 6 Luna 均不包含它们。`GET /admin/sub-admission` 检查顺序；专用池无可用账号时跳过。优先级只调整两个 CPA Luna 目标，不抢占原有更高优先级的非 CPA 目标。
- 可复现回归（不消费额度）：`python -m pytest -q tests/test_cpa_fingerprint.py tests/test_cpa_live_recovery.py tests/test_cpa_account_aggregation.py`。生产自动触发须另观察一次自然恢复，不能用手动改状态替代。
