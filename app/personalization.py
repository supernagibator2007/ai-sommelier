"""Пользователи, история реакций, избранное и вкусовой профиль."""
import argparse
import json
from contextlib import nullcontext
from uuid import UUID, uuid4

from .llm import parse_query
from .profile import attributes, build_profile, pack_reason, unpack_reason

HISTORY = """
    SELECT f.wine_slug AS slug, f.action, f.reason, f.recipient, f.created_at,
           w.name, w.color, w.sweetness, w.region, w.grape_varieties, w.taste_profile
    FROM feedback f LEFT JOIN wines w ON w.slug = f.wine_slug
    WHERE f.user_id = %(uid)s ORDER BY f.id
"""
FAVORITES = """
    SELECT w.slug, w.name, w.color, w.sweetness, w.region, w.grape_varieties,
           w.taste_profile, w.source_url, w.active
    FROM favorites f JOIN wines w ON w.slug = f.wine_slug
    WHERE f.user_id = %(uid)s ORDER BY f.created_at DESC, w.slug
"""
ACTIONS = ("view", "like", "dislike", "preference", "favorite", "unfavorite")
RECIPIENTS = ("self", "gift", "group", "other")


def create_user(engine):
    uid = str(uuid4())
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO users (id) VALUES (%(uid)s)", {"uid": uid})
    return uid


def load_profile(conn, user_id, *, lock=False):
    sql = "SELECT taste_profile FROM users WHERE id = %(uid)s"
    if lock:
        sql += " FOR UPDATE"
    profile = conn.exec_driver_sql(sql, {"uid": str(UUID(str(user_id)))}).scalar_one_or_none()
    if profile is None:
        raise ValueError("Пользователь не найден. Создайте профиль через python -m app.personalization new")
    return profile


def record(engine, user_id, action, slug=None, reason=None, recipient="self", *, connection=None, traits=None):
    if action not in ACTIONS or recipient not in RECIPIENTS:
        raise ValueError("Неизвестное действие или получатель.")
    if action == "preference" and (slug or not reason or recipient != "self"):
        raise ValueError("Для личного предпочтения нужен текст без указания вина.")
    if action != "preference" and not slug:
        raise ValueError("Для этого действия нужен slug вина.")
    favorite = action in ("favorite", "unfavorite")
    if favorite and recipient != "self":
        raise ValueError("Избранное относится только к личному профилю.")
    if action in ("preference", "dislike", "like") and reason and recipient == "self":
        if traits is None:
            traits = parse_query(f"Действие {action}. Извлеки, что желательно и чего избегать "
                                 f"в будущем подборе с учётом смысла оценки. Текст: {reason}")
        signals = attributes(traits)
        if action == "preference" and not signals:
            raise ValueError("Не удалось определить предпочтение. Уточните, что нравится или чего избегать.")
        reason = pack_reason(reason, signals)
    user = {"uid": str(UUID(str(user_id)))}
    with (nullcontext(connection) if connection is not None else engine.begin()) as conn:
        # Блокируем только текущего пользователя до сохранения пересчитанного профиля.
        previous = load_profile(conn, user_id, lock=True)
        if slug and action != "unfavorite":
            found = conn.exec_driver_sql(
                "SELECT 1 FROM wines WHERE slug = %(slug)s AND active", {"slug": slug}
            ).scalar_one_or_none()
            if found is None:
                raise ValueError(f"В активном каталоге нет вина {slug}")
        if favorite:
            sql = ("INSERT INTO favorites (user_id, wine_slug) VALUES (%(uid)s, %(slug)s) "
                   "ON CONFLICT (user_id, wine_slug) DO NOTHING" if action == "favorite" else
                   "DELETE FROM favorites WHERE user_id = %(uid)s AND wine_slug = %(slug)s")
            conn.exec_driver_sql(sql, dict(user, slug=slug))
        else:
            conn.exec_driver_sql("""
                INSERT INTO feedback (user_id, wine_slug, action, reason, recipient)
                VALUES (%(uid)s, %(slug)s, %(action)s, %(reason)s, %(recipient)s)
            """, dict(user, slug=slug, action=action, reason=reason, recipient=recipient))
        if recipient != "self":
            return previous
        events = conn.exec_driver_sql(HISTORY, user).mappings().all()
        favorites = conn.exec_driver_sql(FAVORITES, user).mappings().all()
        profile = build_profile(events, favorites)
        conn.exec_driver_sql(
            "UPDATE users SET taste_profile = CAST(%(profile)s AS jsonb) WHERE id = %(uid)s",
            dict(user, profile=json.dumps(profile, ensure_ascii=False)),
        )
        return profile


def inspect_user(engine, user_id, command):
    with engine.connect() as conn:
        profile = load_profile(conn, user_id)
        if command == "show":
            return profile
        sql = HISTORY if command == "history" else FAVORITES
        rows = conn.exec_driver_sql(sql, {"uid": str(UUID(str(user_id)))}).mappings().all()
        keys = ("slug", "name", "action", "recipient", "reason", "created_at", "active", "source_url")
        result = [{k: row[k] for k in keys if k in row} for row in rows]
        for item in result:
            if item.get("reason") and item["recipient"] == "self":
                item["reason"] = unpack_reason(item["reason"])[0]
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("new", "show", "history", "favorites", *ACTIONS))
    parser.add_argument("value", nargs="?", help="slug вина или текст для preference")
    parser.add_argument("--user", type=UUID, help="UUID пользователя")
    parser.add_argument("--reason", help="причина оценки")
    parser.add_argument("--recipient", choices=RECIPIENTS, default="self")
    args = parser.parse_args()
    if (args.command == "new") != (args.user is None):
        parser.error("Укажите --user UUID для всех команд, кроме new.")
    if (args.command in ACTIONS) != bool(args.value):
        parser.error("Для реакции укажите slug вина, для preference — текст. Остальные команды без значения.")
    from sqlalchemy.exc import SQLAlchemyError
    from .database import engine

    try:
        if args.command == "new":
            print(create_user(engine))
            return
        if args.command in ACTIONS:
            explicit = args.command == "preference"
            result = record(engine, args.user, args.command, None if explicit else args.value,
                            args.value if explicit else args.reason, args.recipient)
            if args.recipient != "self":
                print("Событие сохранено в истории. Личный профиль не изменился.")
        else:
            result = inspect_user(engine, args.user, args.command)
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    except (ValueError, SQLAlchemyError) as exc:
        raise SystemExit(str(exc)[:450]) from None


if __name__ == "__main__":
    main()
