"""Поиск активных вин по косинусному сходству в pgvector."""
import argparse
import json

from .embeddings import DIMENSIONS, embed, query_text

SEARCH = """
    SELECT slug, name, winery, region, color, sweetness, source_url,
           1 - (embedding <=> CAST(%(query)s AS vector)) AS similarity,
           count(*) OVER () AS indexed
    FROM wines
    WHERE active AND embedding IS NOT NULL AND vector_dims(embedding) = %(dims)s
    ORDER BY similarity DESC, slug
    LIMIT %(limit)s
"""


def search(engine, query, limit=3):
    if limit < 1:
        raise ValueError("Количество результатов должно быть положительным.")
    vector = embed([query_text(query)])[0]
    params = {"query": json.dumps(vector, allow_nan=False), "dims": DIMENSIONS, "limit": limit}
    with engine.connect() as conn:
        hits = conn.exec_driver_sql(SEARCH, params).mappings().all()
    return [dict(row) for row in hits]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="+", help="описание желаемого вина")
    parser.add_argument("--limit", type=int, default=3, help="число результатов")
    args = parser.parse_args()
    from sqlalchemy.exc import SQLAlchemyError
    from app.database import engine

    try:
        rows = search(engine, " ".join(args.query), args.limit)
    except (ValueError, RuntimeError, SQLAlchemyError) as exc:
        raise SystemExit(str(exc)[:450]) from None
    if not rows:
        raise SystemExit("Нет активных вин с векторами. Выполните python -m pipeline.embeddings")
    print(f"Карточек в поиске: {rows[0]['indexed']} · показано: {len(rows)}")
    for n, wine in enumerate(rows, 1):
        print(f"{n}. {wine['name']} · сходство {wine['similarity']:.4f}")
        print(f"   {wine['winery']} · {wine['region']} · {wine['color']} {wine['sweetness']}")
        print(f"   {wine['source_url']}")


if __name__ == "__main__":
    main()
