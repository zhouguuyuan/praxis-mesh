# 工作台模型调度

“模型调度”页集中展示真实运行池、调用和额度，并允许图形编辑 Super/Sub 的**候选成员及顺序**。任务能力建议收在页面底部的高级设置，不再单独占一页。

## 连接和使用

已有实例直接运行 `praxismesh open`。从「服务连接」核对任务执行器上次报告的地址与工作台网关配置；两者可能不同，平台不会自动切换。外部托管实例只可查看状态，不提供启停或版本切换。自管服务可在此显式部署、授权和管理版本。选择「执行目标」可将目标带回所选任务，不会直接执行。

仅新建工作台时，先将 `GATEWAY_URL` 设为核实过的本机服务根地址：

```bash
praxismesh serve --port 8766 --gateway-url "${GATEWAY_URL:?请先核实模型服务地址}" --open-browser
```

使用启动器打开带单次票据的页面；不要把普通地址的新标签页当作已经登录。`praxismesh open` 可重新打开认证入口。票据交换后从地址栏移除，平台凭据不发给网关。

1. 打开“模型调度 → 模型池”，查看各池的“运行中”成员。
2. 点击“管理 Super / Sub”，从网关已有执行目标中添加成员，移除或上下调整顺序。
3. 点击“保存 Super 候选”或“保存 Sub 候选”。提示“候选已保存，运行配置尚未改变”才表示保存成功。
4. 要改变实际运行池，仍须在网关既有发布流程中验证并应用；工作台不会暗中发布、重启或发模型请求。

池至少保留一个成员，这是网关 producer 的既有约束。仅具备 `native_session` 的目标只用于 Super；同时具备 `native_task` 的原生目标也可加入 Sub。界面据网关公开能力过滤，不从模型名猜接入方式。目标认证、Provider 登记及原生会话启动仍由网关负责，本页面不收凭据，也不冒充这些能力已经通过验证。

既有实例可以是混合形态：Sub 使用统一 `model_pools`，Super 仍使用 HTTP `model_aliases`。工作台保留真实成员与格式：兼容 HTTP 池按 Provider/Model 保存，只提供 HTTP 成员；统一池按执行目标 ID 保存，不把历史显示 ID 当作已登记目标，也不自动迁移配置。

发生版本冲突时，刷新配置后检查草稿再保存；页面保留尚未保存的成员编辑，不自动重放写请求。请求超时或响应不兼容时，刷新确认候选实际状态，不能由一次失败响应推断服务端未落盘。

## 数据与状态

- **模型池**：运行快照和候选分开显示，界面使用 Super/Sub；底层历史 `agentos-superior`、`agentos-subordinate` 路由标识保持兼容。
- **额度来源**：保留官方、本地账本、不可用及读数时效。没有读数不填零，不把占位值说成充足。
- **调用尝试**：显示当前与最多十条最近尝试；成功调用不再显示“错误类别未知”。不显示账号、提示词或项目正文。
- **已报告用量**：折叠展示 token 读数；部分读数和未提供读数明确区分，不代表全部费用或 Task 验收。

未传 `--gateway-url` 不请求网关，显示未配置而非离线。地址仅接受本机 HTTP(S) 根地址，不接受用户信息、子路径、查询、fragment 或重定向。参数不启动网关、不读其配置文件/凭据/账本，不更改运行实例的启动参数。

## API 与安全边界

| 平台接口 | 固定上游接口 | 行为 |
| --- | --- | --- |
| `GET /api/gateway` | `GET /admin/health`、`GET /admin/model-config`、`GET /admin/quota` | 三个独立只读来源，单个失败不抹去其他来源 |
| `GET /api/gateway/pools` | `GET /admin/model-config` | 点击管理后读取候选、运行池、公开执行目标与 CAS revision |
| `PUT /api/gateway/pools` | `PUT /admin/model-config/pools` | 只替换 Super/Sub 一个池的有序目标 ID，要求当前 revision |

原 `GET /api/gateway` 仍拒绝写入，不是任意网关代理。新增写接口沿用平台身份、Host、Origin 校验；仅发送池名、目标 ID 和 revision，不转发平台 Bearer/cookie。读响应上限 1 MiB；读有短超时，候选保存允许既有隔离 loader 的执行时间，不自动重试。公开投影丢弃原始 YAML、账号、密钥、认证引用与上游错误正文。

不会自动轮询额度、刷新账号、启用新渠道、切换账号或付费 fallback。上游要求额外认证时明确失败，不从安装目录导入凭据。

## 验证与回退

`tests/test_gateway_management.py` 验证投影、错误、冲突、授权和不转发凭据；平台不安装插件实现即可运行 HTTP 契约测试：

```bash
python -m pip install -e '.[api,dev]'
python -m pytest tests/test_gateway_management.py tests/test_gateway_view.py -q
```

[候选存储集成测试](../packages/orchestra/tests/test_platform_pool_store.py) 验证平台 HTTP → 网关 HTTP → 唯一候选存储。安装两包测试依赖后，在仓库根目录执行 `python -m pytest packages/orchestra/tests/test_platform_pool_store.py`。

浏览器 `apps/web/tests/usability.spec.ts` 验证增删排序、冲突恢复、原生目标过滤和窄屏布局。以上使用临时配置/合成目标，不证明真实 Provider 认证、账号额度或模型任务成功。

未保存的改动可直接撤销；已保存的候选可重新选择原成员和顺序后保存。运行配置并未由工作台修改，因此不存在工作台暗中执行的运行池回退。代码发布回退沿用实例既有版本发布流程，不能用旧数据库覆盖新业务写入。

实现通过 HTTP 消费可选执行器 `orchestra/{app,model_management,targets}.py` 的既有 producer、CAS 和 loader，不 import 插件实现，没有第二份配置真源。
