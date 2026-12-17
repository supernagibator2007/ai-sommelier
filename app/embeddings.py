"""Общий клиент локальной модели для карточек и поисковых запросов."""
import math
import os

import requests

MODEL = "qwen3-embedding:0.6b"
DIMENSIONS = 1024
TASK = ("Given a user's wine preferences, retrieve wine descriptions that match "
        "the desired taste, aroma, style, occasion and food pairing.")


def query_text(query):
    if not query.strip():
        raise ValueError("Введите непустой поисковый запрос.")
    return f"Instruct: {TASK}\nQuery: {query.strip()}"


def embed(texts):
    if not texts:
        return []
    url = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    try:
        response = requests.post(
            url + "/api/embed",
            json={"model": MODEL, "input": texts, "truncate": False},
            timeout=(5, 180),
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"Ошибка обращения к Ollama на {url}: {exc}") from exc
    if response.status_code == 404:
        raise RuntimeError(f"Проверьте адрес Ollama и установку модели: ollama pull {MODEL}")
    if not response.ok:
        raise RuntimeError(f"Ollama HTTP {response.status_code}: {response.text[:200]}")
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError("Ответ Ollama не удалось прочитать как JSON.") from exc
    vectors = data.get("embeddings") if isinstance(data, dict) else None
    if not isinstance(vectors, list) or len(vectors) != len(texts):
        raise RuntimeError("Ollama вернула неверное количество векторов.")
    for v in vectors:
        if (not isinstance(v, list) or len(v) != DIMENSIONS
                or not all(type(x) in (float, int) and math.isfinite(x) for x in v)
                or math.hypot(*v) < 1e-12):
            raise RuntimeError(f"Некорректный вектор Ollama. Нужен ненулевой вектор размерности {DIMENSIONS}.")
    return vectors
