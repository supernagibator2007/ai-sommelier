"""Импорт полного каталога или отдельного снимка ассортимента магазина."""
import argparse
import csv
import json
import re
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.database import ROOT, engine

FIELDS = """slug source_url name winery region grape_varieties color sweetness
alcohol_min alcohol_max serving_temp_min serving_temp_max food_pairings
user_rating guide_rating image_url description""".split()

# Имена столбцов заданы в коде. Данные передаются одним параметром JSON.
columns = ", ".join(FIELDS)
updates = ", ".join(f"{key}=excluded.{key}" for key in FIELDS[1:])
UPSERT = f"""
INSERT INTO wines ({columns})
SELECT {columns} FROM jsonb_populate_recordset(NULL::wines, CAST(:rows AS jsonb))
ON CONFLICT (slug) DO UPDATE SET {updates}, active=true,
    taste_profile = CASE WHEN wines.description IS NOT DISTINCT FROM excluded.description
                         THEN wines.taste_profile END,
    embedding = CASE WHEN (wines.name,wines.description,wines.grape_varieties,wines.food_pairings,
                           wines.winery,wines.region,wines.color,wines.sweetness)
                     IS NOT DISTINCT FROM
                          (excluded.name,excluded.description,excluded.grape_varieties,excluded.food_pairings,
                           excluded.winery,excluded.region,excluded.color,excluded.sweetness)
                     THEN wines.embedding END
"""
GRAPES = """
INSERT INTO grape_profiles (name)
SELECT DISTINCT unnest(grape_varieties) FROM wines WHERE active
ON CONFLICT (name) DO NOTHING
"""
OFFERS = """
INSERT INTO wine_offers(wine_slug, price, stock_quantity, source)
SELECT wine_slug, price, stock_quantity, :source
FROM jsonb_to_recordset(CAST(:rows AS jsonb))
AS offers(wine_slug text, price numeric, stock_quantity integer)
"""


def read_wines(path):
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise ValueError("Ожидается непустой массив карточек")
    seen = set()
    for row in rows:
        if set(row) != set(FIELDS):
            raise ValueError("Ожидаются 17 полей каталога")
        slug = row["slug"]
        if not slug or slug in seen or row["source_url"] != f"https://vino-svoe.ru/wines/{slug}":
            raise ValueError(f"Дубль или неверный URL: {slug}")
        seen.add(slug)
    return rows


def read_offers(path):
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames != ["wine_slug", "price", "stock_quantity"]:
            raise ValueError("Заголовок CSV должен быть wine_slug,price,stock_quantity")
        for number, row in enumerate(reader, 2):
            if None in row or None in row.values():
                raise ValueError(f"Строка {number}: нужны три поля")
            slug, price, stock = [v.strip() for v in row.values()]
            if not slug or slug in rows or not (price or stock):
                raise ValueError(f"Строка {number}: пустая запись или дубль {slug}")
            if price and (not re.fullmatch(r"[0-9]{1,10}(?:[.][0-9]{1,2})?", price)
                          or not price.strip("0.")):
                raise ValueError(f"Строка {number}: некорректная цена")
            if stock and not re.fullmatch(r"[0-9]+", stock):
                raise ValueError(f"Строка {number}: некорректный остаток")
            rows[slug] = dict(wine_slug=slug, price=price or None, stock_quantity=stock or None)
    if not rows:
        raise ValueError("Пустой CSV. Предыдущий ассортимент сохранён")
    return list(rows.values())


def seed(conn, rows):
    conn.execute(text("UPDATE wines SET active=false WHERE active"))
    conn.execute(text(UPSERT), {"rows": json.dumps(rows, ensure_ascii=False, allow_nan=False)})
    conn.execute(text(GRAPES))


def import_offers(conn, rows, source):
    known = set(conn.scalars(text("SELECT slug FROM wines WHERE active")))
    unknown = {r["wine_slug"] for r in rows} - known
    if unknown:
        raise ValueError(f"Неизвестные позиции: {', '.join(sorted(unknown)[:5])}")
    conn.execute(text("DELETE FROM wine_offers"))
    conn.execute(text(OFFERS), {"rows": json.dumps(rows), "source": source})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offers", type=Path, help="Полный CSV одного магазина")
    args = parser.parse_args()
    rows = read_offers(args.offers) if args.offers else read_wines(ROOT / "data/wines_clean.json")
    with engine.begin() as conn:
        for statement in (ROOT / "schema.sql").read_text(encoding="utf-8").split(";"):
            if statement.strip():
                conn.exec_driver_sql(statement)
        if args.offers:
            import_offers(conn, rows, args.offers.name)
        else:
            seed(conn, rows)
        counts = conn.execute(text("""
            SELECT (SELECT count(*) FROM wines WHERE active),
                   (SELECT count(*) FROM grape_profiles),
                   (SELECT count(*) FROM wine_offers)
        """)).one()
    print("Вин: %d, меток сортов: %d, предложений: %d" % tuple(counts))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, SQLAlchemyError) as error:
        raise SystemExit(str(error)[:450]) from None
