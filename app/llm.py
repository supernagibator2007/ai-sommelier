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

from .prompts import DIALOGUE, NUMBERED_TURN, QUERY, TASTE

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
    tannin_min: int | None = Field(None, ge=1, le=5)
    tannin_max: int | None = Field(None, ge=1, le=5)
    semantic_query: str | None = Field(None, max_length=1000)
    avoid_query: str | None = Field(None, max_length=1000)

    @field_validator("region", "semantic_query", "avoid_query", "occasion")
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
        if self.tannin_min is not None and self.tannin_max is not None and self.tannin_min > self.tannin_max:
            raise ValueError("Некорректный диапазон интенсивности танинов")
        if self.region in self.exclude_regions or self.color in self.exclude_colors:
            raise ValueError("Противоречивые условия")
        return self


class NumberedTurn(Schema):
    """Уточнение по списку. Здесь модель не может назначать фильтры."""
    action: Literal["explain", "compare", "more", "similar", "clarify", "other"]
    refs: list[int] = Field(default_factory=list, max_length=10)
    limit: int | None = Field(None, ge=1)


class Decision(Schema):
    """Модель возвращает намерение и только изменения текущего подбора."""
    action: Literal[
        "update", "choose", "cheaper", "more", "similar", "explain", "compare",
        "like", "dislike", "favorite", "unfavorite", "preference", "resolve",
        "reset", "help", "clarify", "out_of_scope", "cancel",
    ]
    refs: list[int] = Field(default_factory=list, max_length=10)
    limit: int | None = Field(None, ge=1)
    changes: Query = Field(default_factory=Query)
    clear: list[str] = Field(default_factory=list, max_length=len(Query.model_fields))
    question: str | None = Field(None, max_length=250)

    @field_validator("clear")
    @classmethod
    def valid_keys(cls, keys):
        if set(keys) - Query.model_fields.keys():
            raise ValueError("Можно снять только существующие поля Query")
        return keys

    @field_validator("refs")
    @classmethod
    def unique_refs(cls, refs):
        return list(dict.fromkeys(refs))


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
    # В грамматике Ollama явно отделяем размер выдачи от цены и номера.
    if schema in (Decision, NumberedTurn):
        fmt["required"].append("limit")
    if schema is NumberedTurn:
        fmt["required"].append("refs")
    if schema is Decision:
        fmt["properties"]["clear"]["items"]["enum"] = list(Query.model_fields)
    if schema in (Query, Decision):
        fields = fmt["$defs"]["Query"] if schema is Decision else fmt
        fields["properties"]["food"] = {"anyOf": [
            {"type": "string", "enum": foods()}, {"type": "null"}
        ]}
    # Схема задаёт грамматику Ollama. В сообщении убираем служебные заголовки.
    def compact(node):
        if isinstance(node, dict):
            return {k: compact(v) for k, v in node.items() if k not in ("title", "default")}
        if isinstance(node, list):
            return [compact(v) for v in node]
        return node

    prompt += "\nСхема ответа JSON\n" + json.dumps(compact(fmt), ensure_ascii=False, separators=(",", ":"))
    payload = {
        "model": MODEL, "stream": False, "format": fmt,
        "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": text}],
        "options": {"temperature": 0, "num_ctx": 8192 if schema in (Decision, NumberedTurn) else 4096,
                    "num_predict": 900},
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
            error = exc.errors(include_input=False)[0]
            payload["messages"].append({"role": "assistant", "content":
                                        data.get("message", {}).get("content", "")[:2000]})
            payload["messages"].append({"role": "user", "content":
                f"Исправь JSON. Поле {error['loc']}. {error['msg']}"})


def parse_query(text):
    """Разовый запрос. Проверка структуры и диапазонов выполняется в Query."""
    return ask(QUERY, text, Query)


def card_context(current):
    """Сокращаем длинные списки только в промпте. В чате остаются все карточки."""
    for fields in (("name", "winery", "color", "sweetness", "price", "region", "grape_varieties", "reasons"),
                   ("name", "winery", "price"), ("name",)):
        cards = []
        for index, wine in enumerate(current, 1):
            info = {k: wine[k] for k in fields if wine.get(k) is not None}
            cards.append({"number": index, **info})
        if len(json.dumps(cards, ensure_ascii=False)) <= 6500:
            return cards
    return []


def interpret(message, state):
    """Передаём только контекст текущего чата, без UUID, SQL и векторов."""
    current = state.get("cards", [])
    # Модель различает ссылки, количество и прочие числа без списка блюд и фильтров.
    numbers = re.findall(r"[+-]?\d+(?:[.,]\d+)?", message)
    if current and numbers and not state.get("pending") and not state.get("last_question"):
        request = {"card_count": len(current), "message": message}
        choice = ask(NUMBERED_TURN, json.dumps(request, ensure_ascii=False), NumberedTurn)
        if choice.action == "more":
            # Если Qwen пропустила размер страницы или записала его в refs,
            # можно восстановить одно явно указанное количество.
            limit = choice.limit
            if limit is None and len(numbers) == 1:
                amount = numbers[0].lstrip("+")
                if not amount.isdecimal() or int(amount) < 1:
                    return Decision(action="clarify", question="Сколько вин показать? Укажите целое число от 1.")
                limit = int(amount)
            return Decision(action="more", limit=limit)
        if choice.action != "other":
            return Decision.model_validate(choice.model_dump())
    context = {
        "filters": state.get("filters", {}), "cards": card_context(current), "card_count": len(current),
        "pending": state.get("pending"), "last_question": state.get("last_question"),
        "relax_options": state.get("options", {}), "message": message,
    }
    return ask(DIALOGUE, json.dumps(context, ensure_ascii=False, separators=(",", ":")), Decision)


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
