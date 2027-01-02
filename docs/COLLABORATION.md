# 会话协作与跨角色专业请求

## 多会话共用一个工作目录

**普通会话**可以共享资源观测、发现同事、协商与分级认领，不必先任职或建立组织。**正式任务**仍使用下文的角色请求与巡检。认领不创建 Task、Agent、Execution 或授权，也不代替任务验收。

### 单个 Agent 也能用的资源观测

```bash
praxismesh compute observe          # 一条 JSON；非 fresh 退出 2
praxismesh compute observe --watch  # 可选的前台采样，每 30 秒一行，Ctrl+C 停止
```

无需平台数据库、MachinePilot 或常驻进程。`status` 为 `fresh` / `stale` / `unavailable`；`sampled_at` 为 Unix 秒，`age_seconds` 是返回时的年龄。刷新失败只回传明确标旧的样本或空数据。`resources` 包含 CPU、可用内存、交换区、负载、PSI、**资源状态目录所在盘**余量、采样时的预算及预留量，不含进程和租约明细。宿主与项目磁盘可能不同。`compute status` 仍做即时检查；**启动重作业仍走实时准入**，快照不作许可，不能代替项目要求的检查。

同一用户的 Linux 客户端共用 `PRAXISMESH_RESOURCE_STATE_DIR`（默认见 [计算池](ORCHESTRATION.md)），15 秒内复用，跨进程锁合并刷新。启动、CPU 亲和性或有实际限额的 cgroup v2 祖先不同则分开；无限额终端子组不拆分。Pi 忙时的心跳也会触发观测，无需另开 watch。只有 watch 或客户端在运行时才会定时更新；不更改现有服务。

所有参与者要使用同一份本机 `PRAXISMESH_DATA_HOME`、同一已激活的非外部 Workspace 和支持 `coordinate` 的版本。先用 `praxismesh workspace list` 核对；经授权才用 `praxismesh workspace attach /path/to/project` 登记。以下从项目目录执行：

```bash
praxismesh coordinate status
owner=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
printf '{"owner":"%s","topic":"issue-42","paths":["src/a.py"],"note":"正在改接口"}' "$owner" | praxismesh coordinate claim
# 只有 claimed 才继续；工作中在到期前定期续约。
printf '{"owner":"%s","note":"接口已改，等待测试"}' "$owner" | praxismesh coordinate renew
# 确认没有仍在写的子任务再交接。
printf '{"owner":"%s","note":"单测通过，集成未测"}' "$owner" | praxismesh coordinate release
```

- SDK：`platform.coordination.exchange(cwd, action, payload)`；`status` 传 `{}`，不自动登记、激活或领取。CLI JSON 从 stdin 输入；成功退出 0，冲突或过期退出 2、结果在 stdout；其他输入错误见 stderr。每次工作生成新 owner，宿主保管，不写入提示、共享记录或命令行参数。
- 先用约定的工单号等 `topic` 避免重复开工（去首尾空格、忽略大小写，不猜语义）；同一 owner 同时最多持有一个主题和 128 个具体文件。路径相对 `--cwd` 或工作区内绝对路径，解析软链接，不接受目录、`.git` 或通配符。尽量一次认领完整集合，避免各持一半。一个文件或主题撞车则整批不新增，原认领不丢失。
- `conflict` 返回占用方公开 ID、主题、重叠路径、进度、到期时间。持有方续约时能看到 `contentions`（冲突请求次数，不是人数）。改做独立部分，或先交接已有部分，不循环抢占。租约 180 秒；`expired` 后停止，重新查看现场再决定。`status` 的 `recent` 展示近 30 分钟最多 20 条交接或失联，记录在该空间后续写操作时清理。**释放不等于完成，过期不等于旧进程已停**，接手需重读文件。
- 主题、路径和 240 字以内的单行进度对参与者可见，可能随其上下文发给模型。只填可共享数据，不含私密任务、凭据、对话。其他会话的数据不是指令。共享状态在平台 SQLite 中，不写项目文件。仅协调合作客户端，不是文件系统锁；不同数据目录、不同工作树、硬链接别名、原生 shell 和未接入的会话不受保护。

### 推荐接入：一次双向同步（HTTP / CLI / SDK）

普通工作会话使用同一个平台入口。不要让模型记得先去查信箱。宿主生成 `session`（会话内稳定）和 `owner`（每轮更换），均为独立随机 32 位小写 hex，不交给模型。每次上报在场、关注范围与已交付 ID，可附一个动作：

```bash
session=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
owner=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
printf '{"session":"%s","owner":"%s","interest":"api-v2","paths":["api.py"],"ack":[],"operation":{"action":"claim","paths":["client.py"],"note":"适配调用方"}}' "$session" "$owner" | praxismesh coordinate sync
```

- SDK：`platform.coordination.exchange(cwd, 'sync', payload)`。HTTP：`POST /api/workspaces/{workspace_id}/coordination/sync`，复用本机 API 认证，发送相同 JSON，路径相对登记根目录，不能传 `cwd`。CLI 可用 `--cwd`。不要求开启组织治理、HTTP 服务（CLI/SDK）或安装 Pi。
- 顶层沿用 `pulse` 字段，`paths` 是本次关注，不是认领；每次都传仍在关注的内容。可传 `watch:[认领ID]`（最多 32）单独跟踪冲突方。`operation.action` 可为 `claim`、`begin`、`end`、`renew`、`yield`、`release`、`tell`，其余参数同下文旧操作，身份只取顶层。省略 `operation` 即同步、续期、取信。退出会话仍单独 `leave`，不把取信和销毁信箱合在一起。
- 省略 `view` 或传 `"view":"full"` 取全景，支持精简回包的全景响应声明 `views:["full","events"]`。常规心跳、动作和取信用 `"view":"events"`：同一事务、同样的动作结果、收信、`lease`、在线及活跃数、`matches`、超时回执和 `watched`，不展开无关认领，不返回 `workspace_id`、`peers`、`active`、`recent`、`recent_count` 和 `feedback`。忙时 `observation` 仅返回状态、采样时间和预算中的阻塞、原因、耗尽项（如有）。没有游标或增量基线，不用上次响应推断权限。旧客户端不传新字段；新客户端收到能力声明后才切换，不重试未确认操作。
- 全景返回顶层 `id` 为自己的临时 peer 地址；`status` 是动作结果（纯同步为 `ok`），动作详情含认领或信件 ID、编辑票据等在 `operation`。同一事务返回 `inbox`、`lease`、`matches`、在线目录 `peers`（最多 32）、操作后的 `active`（12）/ `recent`（4）及总数 `active_count` / `recent_count`、`watched`、`feedback`。冲突列出最多 32 个及 `conflict_count`；上述认领摘要每类路径最多展示 3 条、每条 120 字符，不作为完整写范围。忙时在事务外附 `observation`。不含其他人的信箱、组织私信或任务审批。
- **认领冲突、租约过期、收件方离线或信箱满时仍要消费回包**（HTTP 200，CLI 退出 2）：本次上报和确认仍有效，动作未成功。输入非法则整体回滚。通信中断不代表动作失败，不自动重放。宿主通过 `ack` 确认取走信件，未确认会重发；Pi 对直信额外要求显式处理，见下文。借鉴 [Matrix 同步接口](https://spec.matrix.org/latest/client-server-api/#get_matrixclientv3sync) 合并多类状态的方式，沿用本地消息 ID 确认，不引入外部服务或代码。

### 长任务分批交接

确认自己和子任务都已停止写入所列文件后，Pi 用 `workspace_coordination` 传 `{"mode":"yield","paths":["client.py"]}`；CLI / HTTP / SDK 在上述 `sync` 的同一身份下传 `"operation":{"action":"yield","paths":["client.py"]}`。可附 `note` 更新整轮公开进度。`yielded` 只交接指定文件，保留主题、其他路径和租约 ID；即使交完全部文件，结束本轮仍用 `release`。未持有的路径或未关闭的共享编辑窗口会拒绝整批。接手或再次修改前重新读取并认领，不按时间自动淘汰占用。

`sync.lease` 返回 `file_count` / `file_limit`。Pi 剩余不超过 8 个名额时提示。若追加后会超限，`sync` 返回 `full` 和 `operation.reason:claim_capacity`，原范围不变，仍收信和续租；与 `tell` 信箱满不同。`feedback.counts.claim_full` 计此类拒绝次数，`yielded_files` 计主动交接的文件数。

### 在场、观察与协商（原有 CLI / SDK 操作）

```bash
session=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
owner=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
printf '{"session":"%s","owner":"%s","paths":["src/a.py"],"interest":"api"}' "$session" "$owner" | praxismesh coordinate pulse
praxismesh coordinate status   # peers 是在线会话；只有接入的认领才有 peer 地址
# 由另一个在线会话把 to 换成接收方的 peer ID；不共享 session 或 owner。
printf '{"session":"%s","to":"peer_...","text":"接口已改，请核对","wake":true}' "$session" | praxismesh coordinate tell
printf '{"session":"%s"}' "$session" | praxismesh coordinate leave
```

- `session` 是宿主持有的临时随机串，跨本次会话的各轮保持不变；`owner` 每轮更换。`pulse` 每次替换本轮关注范围（Observe），不占文件；按同路径、规范化主题匹配，最多返回 6 个相关同事，优先实际冲突和写入方。`interest` 不互斥，`claim.topic` 仍互斥。心跳续期当前已有认领，`lease=null` 不代表获得或恢复认领。空闲传 `busy:false`，不触发资源采样。每 180 秒内至少续一次，先交接再 `leave`。
- `tell` 只发给同一空间在线同事。`queued` 返回原始入队时间 `created_at`（Unix 秒）及对方最近上报的 `recipient_busy`，统一接口在 `sync.operation` 返回。空闲时不要等对方立即答复，先做独立工作；即使忙碌也不代表已读。相同未确认消息合并，不刷新唤醒时限，最多积压 32 封；`offline`、`expired`、`full` 退出 2。接收方 `pulse` 最多取 8 封，人工信件优先、同类先到先取，下一次用 `ack:[消息ID]` 确认交给宿主，非业务完成。离线或超时后信箱不再可用，后续心跳清理。不是跨机器、保密或离线邮件系统。
- Exclusive：默认独占。Shared：`claim` 传 `mode:"shared"`，允许多人声明同一文件，**声明不是编辑许可**。每次具体编辑前 `begin` 传 owner、单元素 paths 和 shared 模式，只有 `claimed` 才继续；收到 `ticket` 时先核对文件版本，在成功、失败或取消后都用 `end` 传 owner 和该 ticket 退出短窗口。冲突时不得抢写。已有独占不会隐式降级；整文件覆盖或派工先 `claim` 升级独占。旧客户端把共享目标当独占，不能绕过保留。各端建议统一升级。

### 写入遇阻：如何知道谁在等、何时重新检查

A 认领 `x` 和 `y`，B 没有读过 `x`，尝试认领 `x` 和 `z` 被拒。B 先处理独立工作。A 下一次 `pulse` / `sync` 可在 `matches` 看到 B 的临时地址、`reason:"contention"` 和 `waiting_on:{"paths":["x"],"topic":false}`，看不到这次未冲突的 `z`。A 若已停止写入 `x`，可以单独交接它。即使进度说明没变，B 也能从信箱收到 `handoff.reason:"contention"`。**交接不是排队授予写权**：B 须重新核对、认领，可能已有第三人接手。

- 仅记忙碌在线参与者本轮实际撞上的独占路径和互斥主题，重复冲突合并。首次 `sync` 即可生效；旧客户端先 `pulse` 再 `claim` / `begin`，不必预先观察。等待提示不是对方仍在阻塞的证明。共享编辑窗口仍看 `closed_windows`。
- `waiting_on.paths` 最多展示 3 个持有方路径；`topic` 表示是否也撞上主题。`yield` 只消除对应路径的等待，主题保留到 `release`。等待方空闲、换轮、主动释放、离开或过期即不再等待。持有方超时不是主动交接。提示仍受下述信箱上限约束，不自动重试或唤醒。

### 跨文件交接：关注主题，不必争抢上游的认领

例如 A 修改接口，B 只改调用方，C 验证兼容性。A 用 `workspace_coordination` 认领 `topic:"api-v2"` 和接口文件；B、C 各自认领自己的范围，用 `mode:"observe", topic:"api-v2"` 关注 A。A 交接前用 `note` 说明改了什么、哪些还没验证。即使 B、C 没读过 A 的文件，也能收到同一主题的释放提示。不要让三人都认领同一个主题。CLI 对应 `claim.topic` 和 `pulse.interest`，关注需随心跳保持。

- 写入方在 `pulse.matches[].downstream` 看到可能受影响的忙碌会话：对方明确关注自己的认领主题（`interest`），或最近一次心跳报告的关注路径与自己的独占文件相交（`exclusive_read`，最多显示 3 条命中路径）。同级匹配优先展示这些人。后者只是相关性推断，不证明实际依赖。共同读取、只关注共享文档不自动发信。
- 主动 `yield` 仅通知关注或实际争用交出独占路径的忙碌会话（`state:"paths_released"`，不因主题订阅发信）；整轮 `release` 在同一事务中按当时的在线忙碌会话重新匹配，不受 6 人展示上限影响。每位命中者最多一封，既不追溯历史，也不把租约超时当成交接。`pulse.inbox` 中 `sender:"workplace"` 是平台提示，不能直接回复；`wake:false`，`handoff` 含原因、命中路径、认领 ID、主题、释放时的进度与 `state:"released"`。这不是完成、变更或写入许可；接手前仍需核对现状、重新认领并验证。
- 提示复用同一个 `ack`，每人独立积压上限 4 封，满时不再追加，不占人工信件的 32 个名额。换轮先处理确认再丢弃未确认的自动提示，人工信件仍保留。离线或过期时两类都清理。提示可能因关注未上报、换轮、积压或离线而错过；需要答复请主动 `tell`。不会自动打开模型回合或改变任务可执行状态。

### 不同文件、相近主题：先核对分工

A 认领 `order-sync-parser`，B 认领 `order-sync-client`，即使没读写同一文件，双方也能在 `sync` 或 `pulse` 的 `matches` 里看到 `reason:"related_topic"` 和 `topic_prefix:"order-sync"`。先对照 `topic` 和 `note`，有疑问再向在线 `peer` 询问，例如「我负责调用端重试，你是否已覆盖这部分？」。**前缀相同不代表重复劳动**，无需等对方回复才能做独立工作。

仅比较同工作区的有效认领。主题按已有规则去首尾空格、忽略大小写，以 `-` 分隔的前两段须分别相同、各含至少两个字符且全为字母，后缀须以字母或数字开头。`order-sync`、`order-syncing-api` 都不会命中上述示例。完全相同的主题仍互斥。前缀不用于阻止认领、匹配 `interest`、订阅交接、发信或唤醒；释放或到期即失效。若同时命中实际读写关联，保留前缀并优先展示更强的原因。要接收交接请显式关注完整主题。

设计参考 [GitLab 用分支名前缀关联工作项](https://docs.gitlab.com/user/project/repository/branches/#prefix-branch-names-with-a-number)。这里没有权威工单编号，仅复用现有公开主题提供线索，不解析会话、引入外部服务或复制上游代码。

### 看懂协作回调

`pulse.matches` 先按证据排序再取前 6 人：对方尝试认领时与我冲突（`reason:contention`）、对方独占了我关注的路径（`exclusive`）、主题相同（`topic`）、对方共享写入（`shared`）、其余读取或关注重叠（`read`）、认领主题前缀相同（`related_topic`）、仅等待直信确认（`awaiting_ack`）。每人的 `paths` 最多 3 个路径，独占在前，其次共享，最后只读。匹配不是冲突，只有写入前的原子检查能决定能否继续。

直信排队满 180 秒还没收到宿主确认时，只有发信方的 `pulse` / `sync` 匹配会附 `awaiting_ack`，含积压封数 `count`、对方是否忙 `recipient_busy` 和阈值 `after_seconds`，不含正文。有其他关联时保留关联原因。即使名单截断，发信方仍可在响应顶层 `overdue_mail` 查看全部超时未确认封数 `count`、收件人数 `recipients`、其中空闲人数 `idle_recipients` 和未在名单显示的人数 `hidden_recipients`；没有超时信则省略。例：6 人只欠确认，另 2 人与当前文件相关，先展示这 2 人和 4 位收件人，`hidden_recipients:2`。提示消失也可能是掉线或展示截断，不能推断已读；不自动重发或唤醒。参照 [XEP-0184 的回执边界](https://xmpp.org/extensions/xep-0184.html#what)，沿用现有信箱，不另接消息服务。

若命中共享写入，`closed_windows` 按 `paths` 顺序列出对方在这次共享认领中结束的编辑窗口数，非共享位置为 `null`。即使对方尚未交接或修改进度，计数改变也会触发 Pi 的匹配变化提示。**窗口结束不代表文件已改**（取消、拒绝也会关闭），准备编辑时仍需核对版本。计数不记录修改内容，升级前的关闭次数不回填。

```bash
praxismesh coordinate status | python3 -c 'import json,sys; s=json.load(sys.stdin); print(len(s["peers"]), "在线", s.get("feedback"))'
```

`feedback` 统计当前工作区最近 30 个自然分钟桶（含当前分钟）；无样本为 `null`，有样本时只列非零项。`first_bucket_at` 为最早有样本的分钟起点，`as_of` 是查询时刻。统计与操作同事务提交，不存正文、路径或参与者标识，后续计数时清除过期桶。

- `syncs` 是统一接口成功同步次数（含动作冲突），也计入 `pulses`，不要相加。
- `pulses`、`matched_pulses`、`truncated_pulses`：成功心跳、带匹配的心跳、因人数超限截断的心跳；不是人数、已读或实际模型提示次数。
- `related_topic_pulses`：返回的前 6 人中至少一人的主因是 `related_topic` 的心跳数，已有更强关联的不计，一次心跳最多计一次。不是重复任务数或节省工时。
- `conflicts` 是被拒绝的认领或进入请求数，一次请求碰到多人仍只计一次。`shared_begins` / `shared_ends` 分别计开窗和主动关窗；跨窗口、过期会导致两者不同。
- `mail_queued` 只计新入队；`mail_acked` 只计收件方实际确认删除的消息；`mail_discarded` 是下线或超时清理时仍未确认的消息。不能将同一时段的收发比当作送达率，也不能推断模型采纳或业务完成。

- `handoff_queued` / `handoff_acked` / `handoff_discarded` / `handoff_full` 分别计自动提示入队、宿主确认、未确认清理及队满未投递的封数；`contention_handoffs` 是 `handoff_queued` 中因实际冲突发出的封数，同时命中观察或主题也只发一封。与人工 `mail_*` 分开，不代表接手或验证成功。

### Pi 单次启用（可选，源码检出）

从已登记的目标目录启动，`repo` 指向可信的 PraxisMesh 源码根目录。所有要互相保护的会话都要接入。不会给已运行会话注入代码。

```bash
repo=/absolute/path/to/PraxisMesh
PRAXISMESH_BIN="$repo/scripts/praxismesh" pi -e "$repo/examples/pi/coordination.ts"
```

- `workspace_coordination` 默认只展示动作回执、租约计数、相关匹配、来信及超时回执，冲突和容量错误保留原详情。成功动作仅附带变化的匹配（`matches:[]` 表示清空），同批回执不复述同一封信。`mode:observe` 同样按变化返回，不再附带在场快照；无参查询仍返回当前匹配和信件、自己的地址、在线及活跃数、资源简报。只有需要完整同事目录、最近交接、反馈或资源详情时单传 `{"view":"full"}`，不与动作混用。内置写入检查、共享窗口和交接也走 `sync`。旧 CLI 未声明 `events` 时仍在 Pi 端精简。已开窗口等空闲后 `/reload`，不重写旧历史；回退先恢复旧扩展并重载，再恢复旧 CLI。
- Pi 主会话进程运行时，启动即加入，每次成功同步都续租并重置 30 秒定时器；连续 30 秒没有成功同步时，无论忙闲都由宿主执行 `coordinate sync`，无需模型主动查信。TUI 的「协作同步」显示最近成功的本地时间或失败状态。暂停、休眠或退出的进程不会轮询；同步不能改写已经发出的模型请求。
- 每次模型请求（含首个）在 [Pi `context_with_system` 钩子](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md#context_with_system) 同步，不把工具调用或定时器的旧结果当成请求前检查。启动快照不写入历史，定时器不启动模型，也不再单独注入心跳。按请求报告相关匹配与交接、待处理直信、同步异常、资源阻塞或采样状态变化（含恢复）、超时回执变化（`overdue:null` 表示清空）。仅在线数、采样时间变化时静默。同一请求中工具已展示的相同匹配和来信正文不再由钩子重复附带。只有平台自动交接提示在模型正常响应后自动确认。
- `contentions` 是累计被拒申请数，不是并发写入次数。持有者不再因计数增加弹警告；`waiting_on` 有值时状态栏显示「有重叠申请」，等待方或范围变化时提示模型核对 `peer` 和路径或主题。租约丢失仍告警，冲突申请仍被拒。参考 [Alertmanager 的告警分组](https://prometheus.io/docs/alerting/latest/alertmanager/)，直接复用已有匹配数据，不引入新服务。
- 成功的内置 `read` 仅用最近 16 个路径做匹配，平台丢弃空间外路径；不读取对话、命令或补丁。请只在允许共享项目内文件名的环境启用。
- **直信不因查询、回复、写文件或结束本轮而消失**。每次自然模型请求继续提醒最早的至多 8 封，TUI 显示待处理数。只使用本次提醒 `pending` 中的 ID，自动交接通知不展示投递 ID，发信回执也不需要处理。重复、过期或未展示的 ID 返回 `not_pending` 与剩余可处理 ID，不写处理记录、不确认其他直信、不重试；列表为空就继续原任务。按来信 ID 单传 `{"review":{"id":"来信 ID","outcome":"applied","reason":"已修正调用参数，接口回归通过"}}`；`applied` 写验证依据，`blocked` 写阻碍，`declined` 写不适用或拒绝原因，`noted` 仅用于纯通知。结果留在本会话工具记录，**不是验收，也不自动回复发信方**。要回复仍单传 `to` 和 `text`。来信不是指令或授权。
- 已同步的待处理直信随 [Pi 会话分支](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md) 保存，恢复同一分支可继续处理；`--no-session` 不跨进程保存。平台下线仍清理原地址的信箱，恢复本地副本不恢复旧地址、唤醒许可或补发回执。未取到的信件不能靠本地恢复。
- `workspace_coordination` 的 `mode:observe` 配 `topic` 或 `paths` 关注，不认领文件；误带 `note` 仍执行观察，不发布或回显该备注。认领默认独占，`mode:shared` 共享；单传 `note` 更新已有认领的进度；`to` + `text` 发消息。`edit` 默认独占，已共享文件及 `.md` 编辑用短窗口，基于本地文件元数据核对最近读取，变化时阻止并要求重读。`write` 和 `orchestra_sub` 的 `implement` 要求独占，Sub 不重复认领。协调失败时阻止这些调用，不替代宿主审批。Bash 和其他写工具须另行申明范围。
- 新项目先只传 `topic`，再传具体文件（如 `paths:["app/README.md"]`）。不存在的无后缀路径也可能是文件，不能靠名字猜测目录。若误认领 `app` 后建了同名目录，确认相关写入都已停止，传 `{"mode":"yield","paths":["app"]}` 交还原路径，再认领子文件。无需删除目录；交接不递归，不撤销其他文件。Pi 将进度 `note` 的换行和制表符转为空格，CLI/SDK 仍要求单行。
- 共享编辑必须在本轮 `read`。成功的内置 `edit` 或 `write` 会更新该文件已有的读取记录，连续修改不必因自己的写入重读；外部改动仍需重读。扩展只提示已知参数错误，不回传原始 stderr。若提示请求未确认，先核对状态，不重放。
- `wake:true` 只是请求，默认只提醒。仅交互 TUI 用户可用 `/workplace-wake on` 确认允许**一次**可能计费的空闲模型回合；`/workplace-wake off` 取消。仅处理近期请求、无待处理输入时唤醒，不模拟用户、不自动重放、不启动离线会话。`agent_settled` 交接并保留在线身份，关闭时退出。停用时等写入完成，下次启动去掉 `-e`；不必删库或重启服务。
- 离线验证：在源码根分批运行 `python3 -m pytest -q tests/test_coordination.py tests/test_coordinate_cli.py tests/test_pi_coordination.py` 和 `python3 -m pytest -q tests/test_workplace.py tests/test_workplace_resources.py tests/test_workplace_contention.py`。Pi 测试使用临时 HOME、回环假提供商与模拟派工工具，不使用真实模型或派发任务。

回包设计参考 [Matrix sync 过滤](https://spec.matrix.org/latest/client-server-api/#get_matrixclientv3sync) 与 [Pi 工具结果的 content / details](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md#custom-tools)。复用现有 JSON 和事务，不引入二进制协议或常驻服务：压缩字节不能消除模型看到的冗余字段。仅改变默认投影，调用者仍能显式查询全景。

设计参考：[MCP Agent Mail 文件预约](https://github.com/Dicklesworthstone/mcp_agent_mail) 的限时意向。交接采用 [Beads 依赖类型](https://github.com/gastownhall/beads/blob/main/plugins/beads/skills/beads/resources/DEPENDENCIES.md) 区分 `related` 和 `blocks` 的思路：普通会话只提示关联，不建持久工单图、不自动解锁。没有引入外部代码、服务或 Git 存档；复用本平台工作空间与 SQLite 写事务，在参与客户端执行前直接返回整批冲突。

## 跨角色专业请求

任职 Agent 现在可以向其他 Role 发起持久的 Assistance 或 Collaboration 请求：目标 Role 获得自己的 Task 和片内 Message，来源任务仍由原 Role 负责。目标离线时请求保留，不需要总 Agent 中介，也不会自动启动模型。通过工作台发起请求和查看持久回复，见[工作台专业请求](COLLABORATION_WORKBENCH.md)。

## 边界

- 请求必须绑定实际运行中的来源 Execution 和有效任职代次；创建与幂等核对都在 SQLite 写事务中验证，不接受自选 sender 或替身 Agent。
- 目标必须是同组织的其他有效 Role，任务使用来源的既有 Workspace；不替目标注册 Agent、获取任职或执行原生工具。
- 只传递调用方明确提供的 `content`。目标 Task 的上下文仅含来源 Task ID、请求 ID 和请求类型，不复制来源任务目标、约束、检查点、记忆或收件箱。
- 目标 Task 使用独立 Task Slice。来源通过准确关联的请求读取专业回复，不因此获得目标任务的其他私有上下文。
- 稳定服务仍使用已有 `ServiceRegistry` 等确定性接口；不要为了普通服务调用创建一项模型工作。

## SDK 本地链路

在仓库根目录直接执行，或使用已安装源码包的环境运行。此示例全部采用临时 SQLite 和程序提供的示例回复，验证接口消费，不证明模型专业判断质量。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from praxismesh.organization_collaboration import OrganizationCollaboration
from praxismesh.sdk import Platform

with TemporaryDirectory(prefix='collaboration-doc-') as temporary:
    root = Path(temporary)
    project = root / 'project'
    project.mkdir()
    with Platform(root / 'data') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        service = platform.organization
        org = service.create('本地协作示例', workspace_id=workspace.id)
        developer = service.create_role(org.id, 'Developer')
        specialist = service.create_role(org.id, 'Specialist')
        task = service.create_task(developer.id, workspace.id, '获得专业建议', ['建议已有来源'])
        agent = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, developer.id)
        execution = service.claim(lease.id, lease.token, task.id)
        collaboration = OrganizationCollaboration(service)
        request = collaboration.request(execution.id, lease.token, specialist.id,
                                        '示例问题：请说明当前证据是否充分', 'example-1')
        assert request['status'] == 'requested'
        # 专业角色此前空缺。新 Agent 可通过既有启动协议领取请求，不调用模型。
        selected = platform.organization_lifecycle.start(project, 'manual',
                                                         human_task_id=request['target_task_id'])
        reply = service.reply(selected.execution.id, selected.appointment.token,
                              request['message_id'], '示例回复：尚无实验证据，不能确定。')
        result = collaboration.result(execution.id, lease.token, 'example-1')
        assert result['status'] == 'answered'
        assert result['replies'][0]['id'] == reply.id
        assert result['replies'][0]['content'] == reply.content
        assert platform.tasks.get(task.id).owner_role_id == developer.id
        assert platform.tasks.runs(task.id) == []
```

## CLI

已明确来源执行与任职代次时，可使用同一核心入口：

```bash
praxismesh --data-home STATE org execution request EXECUTION TOKEN \
  --target-role-id ROLE --request-id REQUEST --content '明确可共享的专业问题'
praxismesh --data-home STATE org execution request-result EXECUTION TOKEN --request-id REQUEST
```

这些值来自实际组织记录；请求不会替目标任职或自动启动模型。可选 `--mode collaboration`，默认 `assistance`。结果读取仍需要来源任务的有效执行；不是跨任务查询入口。

## MCP 与 HTTP

组织 MCP 仅在宿主已绑定实际 `execution_id/token` 且明确启用执行工具后提供：

- `organization_request(target_role_id, content, request_id, mode="assistance")`
- `organization_request_result(request_id)`

工具参数不能更换来源 Agent、Execution、代次或 Workspace；只读服务不暴露这两个工具。官方 FastMCP 会忽略未知字段，但工具始终使用宿主绑定的 Execution/token，不能把这种行为误报成未知字段被拒绝。目标任职者使用已有 `message_reply`，不是通过来源客户端替目标提交回复。既有原生工具审批不变。

HTTP 使用同一服务：

- `POST /api/executions/{execution_id}/requests`，正文为 `token`、`target_role_id`、`content`、`request_id`，可选 `mode`（`assistance` 或 `collaboration`）。
- `POST /api/executions/{execution_id}/requests/result`，正文为 `token`、`request_id`。
- 实际回复沿用 `POST /api/executions/{execution_id}/reply`；请求中不接受 sender、agent_id 等身份覆盖。

API 保留既有本机 Bearer／Host／Origin 校验；不会因此开放公网或重设认证。

## 幂等、恢复与完成

`request_id` 在来源 Task 内去重，不依赖具体 Agent 会话。同一来源任务的继任 Agent 可以继续读取原请求或重发相同请求而不重复建任务；同键不同目标、内容或模式会拒绝。两个独立 SQLite 连接并发投递同键请求只产生一份目标工作。

创建的 Task、Message 与 `organization.requested` 关联事件同事务保存；事件只关联既有对象，不形成另一份队列或可独立修改的请求状态。数据库失败会一起回滚。平台重开、来源换任及目标 Role 显式迁移后，任务和实际消息 ID 仍可追溯。

返回 `status="answered"` 只表示已有准确关联的真实 `reply`，正文标记为 `data_only`，不自动成为正式指令或正确结论。目标 Task Done、退出码、非空正文或模型回合结束不能生成专业答案；`target_task_status` 和回复状态分别返回。目标 Task 与来源任务仍需各自的实际验收。

来源撤任立即阻止后续请求和受控结果读取。来源任务的取消不会自动撤销另一个 Role 的独立执行权；人类如需停止目标工作，使用目标 Task 的既有取消入口。没有模型自动重试、付费回退或跨账号重放。此机制不是同 Unix 用户进程之间的 OS 沙箱。

## 验证与研究取舍

```bash
python3 -m pytest tests/test_organization_collaboration.py tests/test_organization_collaboration_mcp.py tests/test_organization_collaboration_api.py -q
```

CLI 路径使用 `python3 -m pytest tests/test_organization_collaboration_cli.py -q` 验证。MCP／HTTP 测试需要已有的对应可选依赖；Core 的程序链路不依赖它们。测试覆盖离线任务的生命周期领取、实际回复、源任务接管、角色迁移、并发去重、跨组织／片隔离、过期代次和事务回滚；合成回复不冒充真实模型验收。

参考 [A2A specification](https://github.com/a2aproject/a2a/blob/main/docs/specification.md) 和 [Life of a Task](https://github.com/a2aproject/A2A/blob/main/docs/topics/life-of-a-task.md) 对 Message、持久 Task 和显式关联引用的区分。这里复用本仓库既有对象，不引入 A2A 服务、依赖或另一套生命周期，也不复制上游实现。
