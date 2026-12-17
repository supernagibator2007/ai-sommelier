"""Пакетная векторизация активных карточек каталога через Ollama."""
import argparse
import json
from time import monotonic

from app.embeddings import DIMENSIONS, MODEL, embed

SELECT = """
    SELECT slug, xmin::text AS revision, name, winery, region, color, sweetness,
           grape_varieties, food_pairings, description,
           vector_dims(embedding) AS dims
    FROM wines WHERE active ORDER BY slug
"""
# xmin меняется при обновлении строки. Вектор устаревшей карточки не записываем.
SAVE = """
    UPDATE wines AS w SET embedding = CAST(p.vec AS vector)
    FROM jsonb_to_recordset(CAST(%(rows)s AS jsonb))
        AS p(slug text, revision text, vec text)
    WHERE w.active AND w.slug = p.slug AND w.xmin::text = p.revision
"""


def wine_text(wine):
    parts = [
        f"{wine['name']}. {wine['color']} {wine['sweetness']}.",
        f"Винодельня: {wine['winery']}. Регион: {wine['region']}.",
    ]
    if wine["grape_varieties"]:
        parts.append("Сорта: " + ", ".join(wine["grape_varieties"]) + ".")
    if wine["description"]:
        parts.append(wine["description"].strip())
    if wine["food_pairings"]:
        parts.append("Гастросочетания: " + ", ".join(wine["food_pairings"]) + ".")
    return "\n".join(parts)


def run(engine, batch_size=16, limit=None, refresh=False):
    if batch_size < 1 or (limit is not None and limit < 1):
        raise ValueError("Размер партии и лимит должны быть положительными.")
    with engine.connect() as conn:
        wines = conn.exec_driver_sql(SELECT).mappings().all()
    if not wines:
        raise RuntimeError("Нет активных вин. Сначала выполните python -m pipeline.seed")
    pending = [w for w in wines if w["dims"] != DIMENSIONS]
    rows = (wines if refresh else pending)[:limit]
    print(f"{MODEL} · готово: {len(wines)-len(pending)}/{len(wines)} · в очереди: {len(rows)}",
          flush=True)
    if not rows:
        print("Все активные карточки уже обработаны.")
        return 0

    start = monotonic()
    saved = 0
    for i in range(0, len(rows), batch_size):
        batch = rows[i:i + batch_size]
        vectors = embed([wine_text(w) for w in batch])
        payload = [
            {"slug": w["slug"], "revision": w["revision"], "vec": json.dumps(v, allow_nan=False)}
            for w, v in zip(batch, vectors, strict=True)
        ]
        with engine.begin() as conn:
            result = conn.exec_driver_sql(SAVE, {"rows": json.dumps(payload)})
            saved += result.rowcount
        print(f"Обработано: {i+len(batch)}/{len(rows)} · записано: {saved} · "
              f"{monotonic()-start:.1f} с", flush=True)
    if saved != len(rows):
        raise RuntimeError("Часть карточек изменилась во время обработки. Повторите запуск.")
    return saved


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-size", type=int, default=16, help="размер партии, по умолчанию 16")
    parser.add_argument("--limit", type=int, help="обработать не более N карточек")
    parser.add_argument("--refresh", action="store_true", help="пересчитать и готовые векторы")
    args = parser.parse_args()
    from sqlalchemy.exc import SQLAlchemyError
    from app.database import engine

    try:
        run(engine, args.batch_size, args.limit, args.refresh)
    except KeyboardInterrupt:
        raise SystemExit("Остановлено. Завершённые партии сохранены.") from None
    except (ValueError, RuntimeError, SQLAlchemyError) as exc:
        raise SystemExit(str(exc)[:450]) from None


if __name__ == "__main__":
    main()
