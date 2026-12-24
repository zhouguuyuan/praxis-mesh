# 本地 embedding 实例

Orchestra 可选提供 OpenAI 兼容的 `POST /v1/embeddings`。这条路径直接消费本地
FastEmbed / ONNX 模型，不进入聊天路由、账号池或付费 API；默认关闭。

## 模型与边界

- 公共模型 ID：`local-bge-small-en-v1.5`。
- 上游模型：`BAAI/bge-small-en-v1.5`，384 维、英文模型、MIT；FastEmbed 0.9.1 为 Apache-2.0。
- CPU 单线程、单次推理；忙时返回 429，不建立无界等待队列。内部 batch=4。
- 请求上限 256 KiB；输入为 1–50 条非空字符串，每条最多 8192 字符，且由模型原生
  tokenizer 检查 **512 token（含特殊 token）**。超长返回 400，不静默截断。
- 支持 `encoding_format=float` 和 OpenAI SDK 所需的 `base64`（little-endian float32）。
- 不支持 token-ID 输入或改变维度；错误返回 OpenAI 错误结构和网关 request id。
- 返回的 usage 是原生 tokenizer 的实际 token 数，不是美元、额度或研究验收。
- 推理路径只读本地缓存；缺依赖或缺模型返回 503，不下载模型、不生成假向量、不付费回退。
- 不记录文本、向量或异常正文。该模型不宣称中文／多语言最优；它也不是研究收益证据。

## 安装与模型准备

资源允许后，在专属环境安装，不将 ONNX 推理依赖塞进现有聊天进程：

```bash
home="${XDG_DATA_HOME:-$HOME/.local/share}/orchestra-embeddings"
uv venv --python python3.12 "$home/venv"
# 在本源码仓根执行；只安装到新实例，保留主实例安装包和原生依赖。
uv pip install --python "$home/venv/bin/python" '.[embeddings]'
```

模型获取是一次显式部署操作。先检查 CPU、RAM、swap、磁盘，用现有资源运行器限制为
一核、1 GiB 左右预算；本机外网走既有 HTTP 代理，模型不需要 API key：

```bash
HTTP_PROXY=http://127.0.0.1:7890 HTTPS_PROXY=http://127.0.0.1:7890 ALL_PROXY=http://127.0.0.1:7890 \
http_proxy=http://127.0.0.1:7890 https_proxy=http://127.0.0.1:7890 all_proxy=http://127.0.0.1:7890 \
HF_HUB_DISABLE_XET=1 HF_HUB_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_IMPLICIT_TOKEN=1 \
MODEL_CACHE="$home/models" "$home/venv/bin/python" -I - <<'PY'
import os
from fastembed import TextEmbedding
model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5", cache_dir=os.environ["MODEL_CACHE"], threads=1)
vector = next(model.embed(["A short deployment connectivity test."], batch_size=1))
assert len(vector) == 384
print("model prepared; dimensions=384")
PY
```

## 配置与部署

在该实例的 `providers.yaml` 配置：

```yaml
settings:
  env_file: ""
  embeddings:
    enabled: true
    cache_dir: /absolute/instance/models
providers: {}
model_aliases: {}
```

只有显式启用 embedding、同时没有聊天 provider、target、alias、group、pool 时，
loader 才接受纯 embedding 实例。不为此创建假 provider，普通聊天配置检查保持原样。

```bash
"$home/venv/bin/orchestra" deploy --home "$home" --config "$home/providers.yaml" --mode service-only
orchestra url --home "$home"
```

`service-only` 不改客户端绑定。已有实例的后续配置修改使用该实例环境中的
`orchestra publish --home "$home" --no-client-settings`，沿用 loader、备份与重启守卫。
不要为启用 embedding 中断主实例的活动原生会话；独立实例拥有独立配置、环境、模型缓存、
unit 和空的本地账本，不复制上游凭据或修改主池。
本机实例通过自己的 systemd drop-in 设置 `CPUQuota=100%`、`MemoryMax=1G`、`TasksMax=64`、
`TOKENIZERS_PARALLELISM=false` 与 `HF_HUB_OFFLINE=1`；不改登记 unit 的原始字节，也不冒称服务持有批处理资源租约。
配置维护者为 Orchestra，替换后端时须保留同一 API／错误语义、真实向量验收及有界并发后才撤去这些限制。

客户端从实例登记读取地址，不写死端口。启用时 `/v1/models` 才声明该模型；
声明、HTTP 健康与真实向量验收是三件事。真实验收至少检查数量／维度、有限非零值、
重复文本一致以及不同文本可区分；还需反向检查未知模型、超长输入、忙碌和缺缓存确实失败。

回退：仅停止该独立实例，保留模型缓存和配置；不要删除主实例账本或重启外部 CPA／SeatMux。

## 复用依据与测试

采用 [Qdrant FastEmbed](https://github.com/qdrant/fastembed) 和
[官方 CPU 使用文档](https://qdrant.tech/documentation/tutorials-basics/generate-embeddings-fastembed/)，
不自写向量算法。相比现有大型 Qwen／BGE-M3 研究模型，当前小模型更适合本机轻量服务；
不安装 Infinity／PyTorch 或新接外部 embedding 服务，避免额外进程栈和费用。
许可证与维度见 [官方支持模型表](https://qdrant.tech/documentation/embeddings/fastembed/)。

针对性测试：`tests/test_embeddings.py`、`tests/test_config.py`、`tests/test_active_models.py`；
部署状态相关测试为 `tests/test_deployment.py`。每次最多三个测试文件，不跑整仓。
