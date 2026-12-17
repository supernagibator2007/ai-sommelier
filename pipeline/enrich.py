"""Извлечение признаков из описаний вин."""
import argparse
import json
import sys
from time import monotonic

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.database import engine
from app.llm import MODEL, extract
from app.taste import extract_fast

SELECT = text("""
    SELECT slug, description FROM wines
    WHERE active AND btrim(description) <> ''
      AND (taste_profile IS NULL OR :refresh)
    ORDER BY slug LIMIT :limit
""")
STATUS = text("""
    SELECT count(*) AS active,
           count(*) FILTER (WHERE btrim(description) <> '') AS described,
           count(taste_profile) FILTER (WHERE btrim(description) <> '') AS processed,
           count(*) FILTER (WHERE btrim(description) <> ''
               AND taste_profile->'features' <> '{}'::jsonb) AS filled
    FROM wines WHERE active
""")
UPDATE = text("""
    UPDATE wines w SET taste_profile = p.profile, embedding = NULL
    FROM jsonb_to_recordset(CAST(:rows AS jsonb))
        AS p(slug text, description text, profile jsonb)
    WHERE w.slug = p.slug AND w.description = p.description AND w.active
      AND (w.taste_profile IS NULL OR :refresh)
""")


def save(batch, refresh):
    with engine.begin() as conn:
        return conn.execute(UPDATE, dict(rows=json.dumps(batch, ensure_ascii=False),
                                         refresh=refresh)).rowcount


def run(limit=None, refresh=False, preview=False, llm=False):
    start = monotonic()
    with engine.connect() as conn:
        rows = conn.execute(SELECT, {"refresh": preview or refresh, "limit": limit}).all()
        if not rows:
            active, described, processed, with_features = conn.execute(STATUS).one()
            if not active:
                print("Нет активных вин. Загрузите каталог командой python -m pipeline.seed")
            elif not described:
                print(f"Активных вин: {active}. В каталоге нет непустых описаний.")
            else:
                print(f"Обработано описаний: {processed}/{described} · с признаками: {with_features}")
                print("Новых описаний нет. Сохранённые профили не изменены.")
            return
    method = MODEL if llm else "rules"
    if preview:
        print("Предпросмотр без записи. Признаки вычисляются заново.")
    print(f"{method} · описаний: {len(rows)}", flush=True)
    batch = []
    filled = saved = errors = 0
    for slug, description in rows:
        try:
            features = extract(description) if llm else extract_fast(description)
        except ValueError as exc:
            print(slug, str(exc)[:180], file=sys.stderr)
            errors += 1
            if errors >= 5:
                raise RuntimeError("Пять ошибок валидации. Проверьте ответы модели.")
            continue
        filled += bool(features)
        profile = {"features": features, "method": "ollama" if llm else "rules"}
        if llm:
            profile["model"] = MODEL
        if preview:
            print(slug, description, json.dumps(profile, ensure_ascii=False), sep="\n", flush=True)
            continue
        batch.append(dict(slug=slug, description=description, profile=profile))
        # Быстрый режим записывает каталог целиком. Долгие ответы Ollama сохраняются сразу.
        if llm:
            saved += save(batch, refresh)
            batch.clear()
            if saved % 10 == 0:
                print(f"Сохранено {saved}/{len(rows)}", flush=True)
    if batch:
        saved += save(batch, refresh)
    print(f"С признаками: {filled}/{len(rows)} · записано: {saved} · {monotonic()-start:.2f} с")
    if errors:
        raise RuntimeError(f"Не обработано из-за ошибок: {errors}. Повторите запуск.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--limit", type=int)
    cli.add_argument("--refresh", action="store_true", help="пересчитать заполненные профили")
    cli.add_argument("--preview", action="store_true", help="просмотр без записи, по умолчанию 3 вина")
    cli.add_argument("--llm", action="store_true", help="использовать Ollama для описаний")
    args = cli.parse_args()
    if args.limit is not None and args.limit < 1:
        cli.error("--limit должен быть положительным")
    try:
        run(args.limit or (3 if args.preview else None), args.refresh, args.preview, args.llm)
    except KeyboardInterrupt:
        sys.exit("Остановлено. Сохранённые профили останутся в БД.")
    except (RuntimeError, SQLAlchemyError) as error:
        sys.exit(str(error)[:450])
