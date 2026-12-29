"""Turn text into vectors with a local Ollama model."""
import json
import logging
import math
import os
from urllib import error, request

logger = logging.getLogger(__name__)
BATCH = 16


class EmbedError(Exception):
    pass


# (text put before a question, text put before a passage), as each model was trained.
PREFIXES = {
    "embeddinggemma": ("task: search result | query: ", "title: none | text: "),
    "qwen3-embedding": ("Instruct: Given a study task, retrieve lecture passages that help with it\nQuery: ", ""),
}


def embed_model():
    return os.getenv("EMBED_MODEL", "embeddinggemma:300m").strip()


def embed(texts, question=False):
    model = embed_model()
    prefix = PREFIXES.get(model.split(":")[0], ("", ""))[0 if question else 1]
    endpoint = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/") + "/api/embed"
    vectors = []
    for start in range(0, len(texts), BATCH):
        batch = [prefix + text for text in texts[start:start + BATCH]]
        body = json.dumps({"model": model, "input": batch}).encode("utf-8")
        try:
            with request.urlopen(request.Request(endpoint, data=body, headers={"Content-Type": "application/json"}), timeout=120) as response:
                found = json.load(response)["embeddings"]
        except error.HTTPError as exc:
            logger.warning("Embedding request refused: %s", exc.code)
            if exc.code == 404:
                raise EmbedError(f"這台電腦還沒有教材查詢用的模型。請執行 ollama pull {model}，再重試。") from exc
            raise EmbedError("教材查詢用的模型發生錯誤，請稍後重試。") from exc
        except (OSError, ValueError, KeyError) as exc:
            logger.warning("Embedding request failed: %s", type(exc).__name__)
            raise EmbedError("無法連接本地模型，請確認 Ollama 已啟動，再重試。") from exc
        if len(found) != len(batch):
            raise EmbedError("教材查詢用的模型回傳資料不完整，請重試。")
        vectors += found
    return vectors


def cosine_distance(a, b):
    size = math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))
    return 1 - sum(x * y for x, y in zip(a, b)) / size if size else 1.0
