"""可选的离线 FastEmbed 能力；不进入聊天模型池或付费路由。"""
from __future__ import annotations

import base64
import json
import logging
import math
import struct
from dataclasses import dataclass
from pathlib import Path

import anyio

MODEL_ID = "local-bge-small-en-v1.5"
SOURCE_MODEL = "BAAI/bge-small-en-v1.5"
DIMENSIONS = 384
MAX_TOKENS = 512
MAX_INPUTS = 50
MAX_TEXT_CHARS = 8192
MAX_BODY_BYTES = 256 * 1024
log = logging.getLogger(__name__)


class EmbeddingError(ValueError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class EmbeddingConfig:
    cache_dir: Path


def parse_embeddings(raw) -> EmbeddingConfig | None:
    """载入期验证配置；关闭时不导入模型依赖、不下载文件。"""
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - {"enabled", "cache_dir"}:
        raise ValueError("settings.embeddings 只接受 enabled 和 cache_dir")
    enabled = raw.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("settings.embeddings.enabled 必须是布尔值")
    if not enabled:
        return None
    cache = raw.get("cache_dir")
    if not isinstance(cache, str) or not cache or not Path(cache).is_absolute():
        raise ValueError("settings.embeddings.cache_dir 必须是显式绝对路径")
    return EmbeddingConfig(Path(cache))


async def read_embedding_body(request) -> dict:
    """先限字节再解析，避免一次请求在内存中无界展开。"""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            raise EmbeddingError(413, "embedding_request_too_large", "embedding 请求上限为 256 KiB")
        body.extend(chunk)
    try:
        parsed = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise EmbeddingError(400, "invalid_json", "请求必须为 JSON 对象") from None
    if not isinstance(parsed, dict):
        raise EmbeddingError(400, "invalid_request", "请求必须为 JSON 对象")
    return parsed


class LocalEmbeddings:
    def __init__(self, config: EmbeddingConfig):
        self.config = config
        self._model = None
        self._tokenizer = None
        self._limiter = anyio.CapacityLimiter(1)

    @staticmethod
    def validate(body: dict) -> tuple[list[str], str]:
        if body.get("model") != MODEL_ID:
            raise EmbeddingError(400, "unknown_embedding_model", f"embedding 模型仅支持 {MODEL_ID}")
        value = body.get("input")
        texts = [value] if isinstance(value, str) else value
        if not isinstance(texts, list) or not 1 <= len(texts) <= MAX_INPUTS:
            raise EmbeddingError(400, "invalid_embedding_input", "input 必须是字符串或 1–50 条字符串列表")
        if any(not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS for text in texts):
            raise EmbeddingError(400, "invalid_embedding_input", "每条 input 必须是非空字符串，且不超过 8192 字符")
        encoding = body.get("encoding_format", "float")
        if encoding not in ("float", "base64"):
            raise EmbeddingError(400, "invalid_encoding_format", "encoding_format 必须为 float 或 base64")
        if "dimensions" in body and (type(body["dimensions"]) is not int or body["dimensions"] != DIMENSIONS):
            raise EmbeddingError(400, "invalid_dimensions", "该模型固定输出 384 维，不支持降维")
        return texts, encoding

    def _load_model(self):
        # 模型获取是显式部署动作；请求路径不联网、不执行远程模型代码。
        from fastembed import TextEmbedding
        from tokenizers import Tokenizer

        model = TextEmbedding(
            model_name=SOURCE_MODEL, cache_dir=str(self.config.cache_dir),
            local_files_only=True, threads=1,
        )
        # 克隆 tokenizer 并取消截断，先准确验长，再交原生 embed()；不静默截断输入。
        tokenizer = Tokenizer.from_str(model.model.tokenizer.to_str())
        tokenizer.no_truncation()
        tokenizer.no_padding()
        return model, tokenizer

    def _encode(self, texts: list[str], encoding: str) -> dict:
        if self._model is None:
            self._model, self._tokenizer = self._load_model()
        token_counts = [len(item.ids) for item in self._tokenizer.encode_batch(texts)]
        if any(count > MAX_TOKENS for count in token_counts):
            raise EmbeddingError(400, "embedding_input_too_long", "该模型每条输入上限 512 token（含特殊 token），请先分块")
        vectors = list(self._model.embed(texts, batch_size=4, parallel=None))
        if len(vectors) != len(texts):
            raise EmbeddingError(503, "embedding_output_invalid", "本地模型输出数量不匹配")
        data = []
        for index, vector in enumerate(vectors):
            floats = [float(value) for value in vector]
            if len(floats) != DIMENSIONS or not all(math.isfinite(value) for value in floats):
                raise EmbeddingError(503, "embedding_output_invalid", "本地模型输出维度或数值无效")
            if not any(floats):
                raise EmbeddingError(503, "embedding_output_invalid", "本地模型返回了零向量")
            value = (base64.b64encode(struct.pack("<384f", *floats)).decode("ascii")
                     if encoding == "base64" else floats)
            data.append({"object": "embedding", "index": index, "embedding": value})
        tokens = sum(token_counts)
        return {"object": "list", "model": MODEL_ID, "data": data,
                "usage": {"prompt_tokens": tokens, "total_tokens": tokens}}

    async def embed(self, body: dict) -> dict:
        texts, encoding = self.validate(body)
        try:
            self._limiter.acquire_nowait()
        except anyio.WouldBlock:
            raise EmbeddingError(429, "embedding_busy", "本地 embedding 正忙；不排队，请稍后重试") from None
        try:
            # 默认等待工作线程退出后才传播取消；容量不提前归还，不遗留后台推理。
            return await anyio.to_thread.run_sync(self._encode, texts, encoding)
        except EmbeddingError:
            raise
        except Exception as exc:
            # 不记录输入、向量或异常正文；请求失败不换模型、不下载、不付费回退。
            log.error("local_embedding_failed error_type=%s", type(exc).__name__)
            raise EmbeddingError(
                503, "embedding_unavailable",
                "本地 FastEmbed 不可用；检查 embeddings extra 和预下载模型缓存，运行时不会联网补齐",
            ) from None
        finally:
            self._limiter.release()
