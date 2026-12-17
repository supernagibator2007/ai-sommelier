"""Локальный разбор запросов и описаний через Ollama."""
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

import requests
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .prompts import QUERY, TASTE

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Query(Schema):
    color: Literal["белое", "красное", "розовое", "оранжевое"] | None = None
    sweetness: Literal["сухое", "полусухое", "полусладкое", "сладкое", "брют", "экстра брют"] | None = None
    region: str | None = None
    grapes: list[str] = []
    exclude_regions: list[str] = []
    exclude_grapes: list[str] = []
    exclude_colors: list[str] = []
    min_price: float | None = Field(None, ge=0)
    max_price: float | None = Field(None, ge=0)
    in_stock: bool | None = None
    food: str | None = None
    food_required: bool | None = False
    acidity: int | None = Field(None, ge=1, le=5)
    body: int | None = Field(None, ge=1, le=5)
    recipient: Literal["self", "gift", "group", "other"] | None = None
    occasion: str | None = None
    tannin_max: int | None = Field(None, ge=1, le=5)
    semantic_query: str | None = None

    @field_validator("region", "semantic_query", "occasion")
    @classmethod
    def clean_text(cls, value):
        return " ".join((value or "").split()) or None

    @field_validator("food")
    @classmethod
    def normalize_food(cls, value):
        if not value or not value.strip():
            return None
        name = " ".join(value.casefold().split())
        for tag in foods():
            if tag.casefold() == name:
                return tag
        raise ValueError("Категория отсутствует в каталоге")

    @model_validator(mode="after")
    def check(self):
        if self.food_required and not self.food:
            raise ValueError("Для обязательного сочетания нужна категория блюда")
        if self.min_price is not None and self.max_price is not None and self.min_price > self.max_price:
            raise ValueError("Некорректный диапазон цен")
        if self.region in self.exclude_regions or self.color in self.exclude_colors:
            raise ValueError("Противоречивые условия")
        return self


class Level(Schema):
    score: int = Field(ge=1, le=5)
    evidence: str = Field(min_length=3)


class Taste(Schema):
    acidity: Level | None = None
    tannin_intensity: Level | None = None
    body: Level | None = None
    aroma_intensity: Level | None = None
    aftertaste_length: Level | None = None
    perceived_sweetness: Level | None = None
    tannin_texture: str | None = None
    aging_text: str | None = None
    aroma_tags: list[str] = Field(default_factory=list, max_length=6)
    taste_tags: list[str] = Field(default_factory=list, max_length=6)
    aftertaste_tags: list[str] = Field(default_factory=list, max_length=6)


@lru_cache
def foods():
    wines = json.loads((ROOT / "data/wines_clean.json").read_text(encoding="utf-8"))
    return sorted({tag for row in wines for tag in row["food_pairings"]})


def ask(prompt, text, schema):
    fmt = schema.model_json_schema()
    if schema is Query:
        fmt["properties"]["food"] = {"anyOf": [
            {"type": "string", "enum": foods()}, {"type": "null"}
        ]}
    prompt += "\nСхема ответа JSON\n" + json.dumps(fmt, ensure_ascii=False, separators=(",", ":"))
    payload = {
        "model": MODEL, "stream": False, "format": fmt,
        "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": text}],
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 900},
    }
    for attempt in range(2):
        try:
            response = requests.post(URL + "/api/chat", json=payload, timeout=(5, 180))
        except requests.RequestException as exc:
            raise RuntimeError(f"Ollama недоступна на {URL}: {exc}") from exc
        if not response.ok:
            raise RuntimeError(f"Ollama HTTP {response.status_code}: {response.text[:200]}")
        data = response.json()
        if data.get("done_reason") == "length":
            raise ValueError("Превышен лимит ответа")
        try:
            return schema.model_validate_json(data.get("message", {}).get("content", ""))
        except ValidationError as exc:
            if attempt:
                raise
            payload["messages"].append({"role": "user", "content":
                "Исправь JSON. " + str(exc.errors(include_input=False)[0]["msg"])})


def parse_query(text):
    query = ask(QUERY, text, Query)
    words = " ".join(text.casefold().split())
    if re.search(r"\b(?:в подарок|на подарок|подарить|для подарка)\b", words):
        if not re.search(r"\bне (?:в подарок|на подарок|подарить|для подарка)\b", words):
            query.recipient = "gift"
    # Явные границы в рублях имеют приоритет над ответом модели.
    amount = r"(\d{1,3}(?: \d{3})+|\d{1,9})(?:[,.](\d{1,2}))?"
    end = r"(?: ?(?:рублей|рубля|руб|р)\b| ?₽|(?=$|[,;.!?](?!\d)| (?:к|для|под|из|на|без|только|желательно|в наличии)\b))"
    for field, prefix, suffix in (
        ("min_price", r"\b(?:от|не дешевле) ", r"(?= до \d)|" + end),
        ("max_price", r"\b(?:до|не дороже|максимум) ", end),
    ):
        prices = re.findall(prefix + amount + "(?:" + suffix + ")", words)
        if len(prices) == 1:
            whole, fraction = prices[0]
            setattr(query, field, float(whole.replace(" ", "") + "." + (fraction or "0")))
    if re.search(r"\b(?:только|обязательно) в наличии\b", words):
        query.in_stock = True
    if not query.color:
        colors = re.findall(r"\b(?:белое|красное|розовое|оранжевое)\b", words)
        if len(colors) == 1 and not re.search(r"\b(не|без|кроме|исключая)\s+" + colors[0], words):
            if colors[0] not in query.exclude_colors:
                query.color = colors[0]
    if not query.sweetness:
        styles = re.findall(r"\b(?:полусухое|полусладкое|сухое|сладкое|экстра брют|брют)\b", words)
        if len(styles) == 1 and not re.search(r"\b(не|без|кроме|исключая)\s+" + styles[0], words):
            query.sweetness = styles[0]
    return Query.model_validate(query.model_dump())


# Прямая характеристика в описании имеет приоритет над оценкой модели.
SCALES = {
    "acidity": {"низкая кислотность": 2, "умеренная кислотность": 3,
                "средняя кислотность": 3, "высокая кислотность": 4},
    "body": {"легкое тело": 2, "умеренное тело": 3, "среднее тело": 3, "полное тело": 4},
}


def explicit_level(scale, text):
    source = text.lower().replace("ё", "е")
    pattern = r"\b(очень )?(" + "|".join(scale) + r")\b"
    matches = list(re.finditer(pattern, source))
    if len(matches) != 1:
        return None
    match = matches[0]
    if re.search(r"\b(не|слишком|не слишком|не очень) $", source[:match.start()]):
        return None
    score = scale[match[2]]
    if match[1]:
        score = {2: 1, 4: 5}.get(score, score)
    return {"score": score, "evidence": text[match.start():match.end()]}


def extract(text):
    if not text or not text.strip():
        raise ValueError("Пустое описание")
    taste = ask(TASTE, text, Taste)

    def norm(s):
        return " ".join(s.casefold().split())

    source = norm(text)
    result = {}
    for key, value in taste.model_dump(exclude_none=True).items():
        if isinstance(value, list):
            value = list(dict.fromkeys(t for t in value if norm(t) and norm(t) in source))
        else:
            quote = value["evidence"] if isinstance(value, dict) else value
            if not norm(quote) or norm(quote) not in source:
                continue
        if value:
            result[key] = value
    for key, scale in SCALES.items():
        level = explicit_level(scale, text)
        if level:
            result[key] = level
    return result


if __name__ == "__main__":
    import sys
    try:
        query = parse_query(" ".join(sys.argv[1:]) or "Красное сухое до 1500 рублей к стейку")
        print(query.model_dump_json(indent=2, exclude_none=True))
    except (RuntimeError, ValueError) as error:
        sys.exit(str(error))
