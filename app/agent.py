"""Диалоговый подбор вин с сохранением контекста в PostgreSQL."""
import argparse
import json
from uuid import UUID, uuid4

from .dialogue import turn
from .personalization import create_user, load_profile


def start(engine, user_id):
    cid = str(uuid4())
    with engine.begin() as conn:
        load_profile(conn, user_id)
        conn.exec_driver_sql(
            "INSERT INTO conversations (id, user_id) VALUES (%(cid)s, %(uid)s)",
            {"uid": str(user_id), "cid": cid},
        )
    return cid


def conversations(engine, user_id):
    with engine.connect() as conn:
        rows = conn.exec_driver_sql("""
            SELECT id, title, updated_at FROM conversations
            WHERE user_id = %(uid)s ORDER BY updated_at DESC
        """, {"uid": str(user_id)}).mappings().all()
        return [dict(row) for row in rows]


def _context(conn, ids, *, lock=False):
    sql = "SELECT context FROM conversations WHERE id = %(cid)s AND user_id = %(uid)s"
    state = conn.exec_driver_sql(sql + (" FOR UPDATE" if lock else ""), ids).scalar_one_or_none()
    if state is None:
        raise ValueError("Этот диалог не найден у пользователя.")
    return state


def history(engine, user_id, chat_id, *, with_context=False):
    ids = {"uid": str(user_id), "cid": str(chat_id)}
    with engine.connect() as conn:
        state = _context(conn, ids, lock=with_context)
        rows = conn.exec_driver_sql("""
            SELECT m.id, m.role, m.content, m.recommendations, m.created_at FROM messages m
            JOIN conversations c ON c.id = m.conversation_id
            WHERE c.id = %(cid)s AND c.user_id = %(uid)s ORDER BY m.id
        """, ids).mappings().all()
        messages = [dict(row) for row in rows]
        return (state, messages) if with_context else messages


def chat(engine, user_id, chat_id, message, *, control=None):
    """Запись пары сообщений, контекста и возможной реакции в одной транзакции."""
    message = message.strip()
    if not message or len(message) > 2000:
        raise ValueError("Введите от 1 до 2000 символов.")
    ids = {"uid": str(user_id), "cid": str(chat_id)}
    with engine.begin() as conn:
        state = _context(conn, ids, lock=True)
        # Кнопка ссылается на конкретный ответ. Проверяем его под блокировкой чата.
        plan = control(conn, state) if control else None
        updated, answer, cards = turn(engine, conn, user_id, state, message, plan=plan)
        conn.exec_driver_sql("""
            UPDATE conversations SET context = CAST(%(state)s AS jsonb), updated_at = now(),
                title = CASE WHEN title = 'Новый диалог' THEN %(title)s ELSE title END
            WHERE id = %(cid)s AND user_id = %(uid)s
        """, dict(ids, state=json.dumps(updated, ensure_ascii=False, allow_nan=False),
                  title=" ".join(message.split())[:70]))
        conn.exec_driver_sql("""
            INSERT INTO messages (conversation_id, role, content, recommendations)
            VALUES (%(cid)s, 'user', %(question)s, '[]'),
                   (%(cid)s, 'assistant', %(answer)s, CAST(%(cards)s AS jsonb))
        """, {"cid": ids["cid"], "question": message, "answer": answer,
              "cards": json.dumps(cards, ensure_ascii=False, allow_nan=False)})
    return {"message": answer, "recommendations": cards, "conversation_id": str(chat_id)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", type=UUID, help="UUID пользователя")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--chat", type=UUID, help="продолжить диалог по UUID")
    mode.add_argument("--list", action="store_true", help="показать диалоги пользователя")
    args = parser.parse_args()
    if (args.chat or args.list) and not args.user:
        parser.error("Нужен --user с идентификатором владельца диалога.")
    from .database import engine
    from sqlalchemy.exc import SQLAlchemyError

    try:
        uid = str(args.user or create_user(engine))
        if args.list:
            items = conversations(engine, uid)
            for item in items:
                print(item["id"], item["title"])
            if not items:
                print("Диалогов пока нет.")
            return
        cid = str(args.chat or start(engine, uid))
        previous = history(engine, uid, cid) if args.chat else []
        print("Чат открыт. Введите запрос после «Вы>» и нажмите Enter.")
        print(f"Продолжить диалог после выхода: python -m app.agent --user {uid} --chat {cid}")
        print("Команды: /help, /reset, /new, /exit")
        for item in previous[-6:]:
            print("Вы>" if item["role"] == "user" else "Сомелье>", item["content"])
        while True:
            text = input("\nВы> ").strip()
            if not text:
                continue
            if text in ("/exit", "выход"):
                break
            if text == "/new":
                cid = start(engine, uid)
                print(f"Новый диалог: python -m app.agent --user {uid} --chat {cid}")
                continue
            try:
                result = chat(engine, uid, cid, text)
                print("Сомелье>", result["message"])
            except (ValueError, RuntimeError) as exc:
                print("Сообщение не сохранено.", str(exc)[:350])
    except (KeyboardInterrupt, EOFError):
        print()
    except (ValueError, SQLAlchemyError) as exc:
        raise SystemExit(str(exc)[:450]) from None


if __name__ == "__main__":
    main()
