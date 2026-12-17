"""Подбор вин по обязательным условиям, вкусу и семантической близости."""
import argparse
import json
from contextlib import nullcontext
from decimal import Decimal
from functools import lru_cache
from uuid import UUID

from .embeddings import DIMENSIONS, embed, query_text
from .llm import ROOT, Query, parse_query
from .ranking import final_score, intensity, rank
from .personalization import load_profile

SOURCE = " FROM wines w LEFT JOIN wine_offers o ON o.wine_slug = w.slug "
FIELDS = """
    SELECT w.slug, w.name, w.winery, w.region, w.color, w.sweetness, w.source_url,
           w.grape_varieties, w.food_pairings, w.description, w.taste_profile,
           w.user_rating, w.guide_rating, o.price, o.in_stock, o.source,
"""
RELAX = {"color": "цвет", "sweetness": "категорию сахара", "region": "регион",
         "grapes": "сорт", "food": "обязательное сочетание с блюдом"}


def normalize(value):
    return " ".join(value.casefold().replace("ё", "е").replace("-", " ").split())


@lru_cache
def labels():
    wines = json.loads((ROOT / "data/wines_clean.json").read_text(encoding="utf-8"))
    names = {normalize(w["region"]): w["region"] for w in wines}
    names.update({normalize(g): g for w in wines for g in w["grape_varieties"]})
    names.update({"крыма": "Крым", "кубани": "Кубань", "шираз": "Сира", "дагестана": "Дагестан"})
    return names


def canonical(value):
    return labels().get(normalize(value), value.strip())


def filters(q):
    """Значения передаются драйверу отдельно от фиксированных фрагментов SQL."""
    conditions, params = {"active": "w.active"}, {}

    def add(key, sql, value):
        if value is not None:
            conditions[key] = sql
            params[key] = value

    add("color", "w.color = %(color)s", q.color)
    add("sweetness", "w.sweetness = %(sweetness)s", q.sweetness)
    add("region", "w.region = %(region)s", canonical(q.region) if q.region else None)
    if q.grapes:
        add("grapes", "w.grape_varieties && CAST(%(grapes)s AS text[])", list(map(canonical, q.grapes)))
    if q.exclude_grapes:
        add("exclude_grapes", "NOT (w.grape_varieties && CAST(%(exclude_grapes)s AS text[]))",
            list(map(canonical, q.exclude_grapes)))
    if q.exclude_regions:
        add("exclude_regions", "w.region <> ALL(CAST(%(exclude_regions)s AS text[]))",
            list(map(canonical, q.exclude_regions)))
    if q.exclude_colors:
        add("exclude_colors", "w.color <> ALL(CAST(%(exclude_colors)s AS text[]))",
            list(map(normalize, q.exclude_colors)))
    if q.food_required:
        add("food", "%(food)s = ANY(w.food_pairings)", q.food)
    for key, op in (("min_price", ">="), ("max_price", "<=")):
        amount = getattr(q, key)
        if amount is not None:
            add(key, f"o.price {op} %({key})s", Decimal(str(amount)))
    add("in_stock", "o.in_stock = %(in_stock)s", q.in_stock)
    return conditions, params


def alternatives(conn, conditions, params):
    """Снимаем по одному условию только для подсчёта. Цена и исключения неизменны."""
    result = {}
    for key in RELAX:
        if key not in conditions:
            continue
        where = " AND ".join(v for k, v in conditions.items() if k != key)
        args = {k: v for k, v in params.items() if k != key}
        count = conn.exec_driver_sql("SELECT count(*)" + SOURCE + "WHERE " + where, args).scalar_one()
        if count:
            result[key] = count
    return result


def semantic_score(query, profile, anchor=None):
    """Имена параметров SQL фиксированы. Нежелательные описания снижают сходство."""
    if anchor is not None:
        return ("1 - (w.embedding <=> CAST(%(vector)s AS vector))", {"vector": anchor})

    saved = profile.get("descriptors", {})
    positive = query.semantic_query or ", ".join(t for t, score in saved.items()
                                                 if score > 0 and t != query.avoid_query)
    negative = query.avoid_query or ", ".join(t for t, score in saved.items()
                                              if score < 0 and t != query.semantic_query)
    positive = " ".join(x for x in (positive, query.food, query.occasion) if x)
    inputs, terms = {}, []
    if positive:
        inputs["vector"] = query_text(positive)
        terms.append("(1 - (w.embedding <=> CAST(%(vector)s AS vector)))")
    if negative:
        inputs["avoid"] = query_text(negative)
        terms.append("(w.embedding <=> CAST(%(avoid)s AS vector))")
    if not inputs:
        return "NULL", {}
    vectors = embed(list(inputs.values()))
    args = {k: json.dumps(v, allow_nan=False) for k, v in zip(inputs, vectors, strict=True)}
    return "(" + " + ".join(terms) + f") / {len(terms)}.0", args


def recommend(engine, query: Query, limit=3, *, user_id=None, exclude=(), similar_to=None,
              connection=None):
    if limit < 1:
        raise ValueError("Количество результатов должно быть положительным.")
    conditions, params = filters(query)
    similarity, vector_args, notes = "NULL", {}, []
    anchor = None
    if skip := sorted(set(exclude) | ({similar_to} if similar_to else set())):
        conditions["skip"] = "w.slug <> ALL(CAST(%(skip)s AS text[]))"
        params["skip"] = skip
    profile = {}
    with (nullcontext(connection) if connection is not None else engine.connect()) as conn:
        if similar_to:
            anchor = conn.exec_driver_sql("""
                SELECT CAST(embedding AS text) FROM wines
                WHERE active AND slug = %(slug)s AND vector_dims(embedding) = %(dims)s
            """, {"slug": similar_to, "dims": DIMENSIONS}).scalar_one_or_none()
            if anchor is None:
                raise ValueError("Для выбранного вина нет актуального вектора. Проверьте pipeline.embeddings.")
            conditions["ready"] = "vector_dims(w.embedding) = %(ready)s"
            params["ready"] = DIMENSIONS
        if user_id is not None:
            if query.recipient in (None, "self"):
                profile = load_profile(conn, user_id)
                if not profile:
                    notes.append("Пока нет личных предпочтений. Подбор по текущему запросу.")
                if profile.get("disliked"):
                    conditions["disliked"] = "w.slug <> ALL(CAST(%(disliked)s AS text[]))"
                    params["disliked"] = profile["disliked"]
                    notes.append("Вина с личным дизлайком исключены.")
            else:
                notes.append("Подбор для другого получателя. Личный профиль отключён.")
        try:
            similarity, vector_args = semantic_score(query, profile, anchor)
            if vector_args:
                similarity = "CASE WHEN vector_dims(w.embedding) = %(dims)s THEN " + similarity + " END"
                vector_args["dims"] = DIMENSIONS
        except RuntimeError as exc:
            notes.append(f"Семантический поиск пропущен. {exc}")
        sql = FIELDS + similarity + " AS similarity" + SOURCE + "WHERE " + " AND ".join(conditions.values())
        rows = conn.exec_driver_sql(sql, {**params, **vector_args}).mappings().all()
        relax = {} if rows else alternatives(conn, conditions, params)
    if vector_args and rows:
        ready = sum(w["similarity"] is not None for w in rows)
        if ready < len(rows):
            notes.append(f"Векторы есть у {ready} из {len(rows)} кандидатов. Запустите python -m pipeline.embeddings")
    if query.food and rows and not any(query.food in w["food_pairings"] for w in rows):
        notes.append(f"Сочетание «{query.food}» у кандидатов не подтверждено.")
    if not rows and any(key in conditions for key in ("min_price", "max_price", "in_stock")):
        notes.append("Неизвестная цена или наличие не подтверждают соответствие заданному ограничению.")
    selected = rank(rows, query, limit, profile=profile)
    if selected and (query.tannin_min or query.tannin_max):
        low, high = query.tannin_min or 1, query.tannin_max or 5
        target = (f"{low}–{high}" if query.tannin_min and query.tannin_max else
                  f"от {low}" if query.tannin_min else f"до {high}")
        levels = [intensity((w["taste_profile"] or {}).get("features") or {}, "tannin_intensity")
                  for w in rows]
        known = [v for v in levels if v is not None]
        matches = sum(low <= v <= high for v in known)
        notes.append(f"Желаемая терпкость {target} из 5. Оценка есть у {len(known)} из {len(rows)} вин. "
                     f"Подтверждённых совпадений по терпкости — {matches}.")
    if selected and any(x is not None for x in (query.acidity, query.body, query.tannin_min, query.tannin_max)):
        if not any(w["taste_profile"] for w in rows):
            notes.append("Вкусовые профили отсутствуют. Проверьте python -m pipeline.enrich")
        elif "T" not in selected[0]["parts"] and "T" not in selected[0]["missing"]:
            notes.append("У кандидатов нет числовых оценок запрошенных свойств. Критерий T пропущен.")
    return {"count": len(rows), "wines": selected, "relax": relax, "notes": notes}


def score_label(wine):
    total = final_score(wine)
    if total is None:
        return "нет данных для оценки"
    label = f"Итог {total:.2f}/100"
    if wine["penalty"]:
        label += f" ({wine['score']:.2f} − {wine['penalty']} за повтор)"
    return label


def display(query, result):
    params = query.model_dump(exclude_none=True, exclude_defaults=True)
    if query.food:
        params["food_required"] = bool(query.food_required)
    print("Параметры", json.dumps(params, ensure_ascii=False, separators=(",", ":")))
    for note in result["notes"]:
        print(note)
    if not result["count"]:
        print("Совпадений нет. Условия сохранены.")
        for key, count in result["relax"].items():
            print(f"Если снять ограничение на {RELAX[key]} — вариантов: {count}")
        return
    print(f"Прошли фильтры: {result['count']} · показано: {len(result['wines'])}")
    for n, wine in enumerate(result["wines"], 1):
        price = f"{wine['price']:g} ₽" if wine["price"] is not None else "цена неизвестна"
        stock = {True: "в наличии", False: "нет в наличии", None: "наличие неизвестно"}[wine["in_stock"]]
        source = f" · {wine['source']}" if wine["source"] else ""
        if wine["source"] == "offers_test.csv":
            source += " (тестовые данные)"
        elif wine["source"] == "offers.csv":
            source += " (в комплектном файле цены и остатки тестовые)"
        print(f"\n{n}. {wine['name']} · {score_label(wine)}")
        print(f"   {wine['winery']} · {wine['region']} · {wine['color']} {wine['sweetness']}")
        if wine["grape_varieties"]:
            print("   " + ", ".join(wine["grape_varieties"]))
        print(f"   {price} · {stock}{source}")
        parts = [f"{k}={v:.3f}" for k, v in wine["parts"].items()]
        parts.extend(f"{k} нет данных" for k in wine["missing"])
        if parts:
            print("   " + " · ".join(parts))
        for reason in wine["reasons"]:
            print("   " + reason)
        print(f"   slug: {wine['slug']}")
        print("   " + wine["source_url"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("message", nargs="*", help="запрос на русском языке")
    parser.add_argument("--filters", help="параметры Query в JSON для проверки без разбора через Qwen")
    parser.add_argument("--user", type=UUID, help="UUID личного профиля")
    parser.add_argument("--limit", type=int, default=3)
    args = parser.parse_args()
    message = " ".join(args.message).strip()
    if bool(message) == bool(args.filters) or args.limit < 1:
        parser.error("Нужен запрос или --filters и положительный лимит.")
    from sqlalchemy.exc import SQLAlchemyError
    from .database import engine

    try:
        query = Query.model_validate_json(args.filters) if args.filters else parse_query(message)
        display(query, recommend(engine, query, args.limit, user_id=args.user))
        profile = f" --user {args.user}" if args.user else ""
        print(f"\nОткрыть новый чат в терминале: python -m app.agent{profile}")
    except (ValueError, RuntimeError, SQLAlchemyError) as exc:
        raise SystemExit(str(exc)[:450]) from None


if __name__ == "__main__":
    main()
