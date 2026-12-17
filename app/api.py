"""Локальный веб-интерфейс сомелье. Запуск: python -m uvicorn app.api:app"""
import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from . import agent
from .database import engine, ROOT
from .dialogue import describe
from .llm import Decision
from .personalization import create_user, inspect_user, load_profile, record
from .recommend import RELAX
from .ranking import final_score

app = FastAPI(title="Сомелье")
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")
User = Annotated[UUID, Header(alias="X-User-ID")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class Message(Input):
    text: str = Field(min_length=1, max_length=2000)


class Control(Input):
    action: Literal["more", "similar", "compare", "relax", "reset", "choose"]
    last_id: int
    index: int = Field(default=1, ge=1)
    count: int = Field(default=3, ge=1, le=100)
    field: str = ""


class Rating(Input):
    message_id: int
    slug: str = Field(min_length=1, max_length=512)
    action: Literal["like", "dislike", "favorite", "unfavorite"]
    reason: str = Field(default="", max_length=500)


@app.exception_handler(SQLAlchemyError)
async def database_error(request, error):
    return JSONResponse({"detail": "Проверьте запуск PostgreSQL и загрузку каталога."}, 503)


@app.exception_handler(RuntimeError)
async def model_error(request, error):
    return JSONResponse({"detail": "Не удалось получить ответ модели. Проверьте Ollama и установку Qwen."}, 503)


@app.exception_handler(RequestValidationError)
@app.exception_handler(ValidationError)
async def invalid(request, error):
    return JSONResponse({"detail": "Не удалось разобрать параметры. Попробуйте изменить запрос."}, 422)


@app.exception_handler(ValueError)
async def problem(request, error):
    return JSONResponse({"detail": str(error)[:250]}, 400)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@lru_cache
def images():
    return {w["slug"]: w.get("image_url") for w in
            json.loads((ROOT / "data/wines_clean.json").read_text(encoding="utf-8"))}


@app.post("/api/users", status_code=201)
def register():
    return {"id": create_user(engine)}


@app.get("/api/me")
def account(uid: User):
    with engine.connect() as conn:
        profile = load_profile(conn, uid)
        reactions = conn.exec_driver_sql("""
            SELECT DISTINCT ON (wine_slug) wine_slug, action FROM feedback
            WHERE user_id=%(uid)s AND recipient='self' AND action IN ('like','dislike')
            ORDER BY wine_slug, id DESC
        """, {"uid": str(uid)}).all()
        favorites = conn.exec_driver_sql("""
            SELECT w.slug, w.name, w.color, w.sweetness, w.region, w.winery, w.source_url,
                   w.active, w.image_url, o.price, o.source, o.in_stock
            FROM favorites f JOIN wines w ON w.slug=f.wine_slug
            LEFT JOIN wine_offers o ON o.wine_slug=w.slug
            WHERE f.user_id=%(uid)s ORDER BY f.created_at DESC
        """, {"uid": str(uid)}).mappings().all()
    return {"profile": profile, "favorites": [dict(w) for w in favorites],
            "ratings": dict(reactions), "chats": agent.conversations(engine, uid)}


@app.get("/api/feedback")
def feedback(uid: User):
    return inspect_user(engine, uid, "history")


@app.delete("/api/favorites/{slug}")
def remove_favorite(uid: User, slug: str):
    record(engine, uid, "unfavorite", slug)
    return {"ok": True}


@app.post("/api/chats", status_code=201)
def new_chat(uid: User):
    return {"id": agent.start(engine, uid)}


def present(item):
    """Убираем дубли карточек в тексте, сохраняя пояснения и предупреждения."""
    cards = item["recommendations"]
    if cards:
        block = "\n\n".join(describe(w, i) for i, w in enumerate(cards, 1))
        item["content"] = item["content"].replace("\n\n" + block, "", 1)
        for w in cards:
            w["total"] = final_score(w)
            w["image_url"] = images().get(w["slug"])
    return item


@app.get("/api/chats/{cid}")
def read_chat(uid: User, cid: UUID):
    state, items = agent.history(engine, uid, cid, with_context=True)
    return {"messages": [present(item) for item in items],
            "filters": state.get("filters", {}), "size": len(state.get("cards", [])),
            "options": {k: RELAX[k] for k in state.get("options", {}) if k in RELAX},
            "question": isinstance(state.get("last_question"), str)}


@app.post("/api/chats/{cid}/messages")
def send(uid: User, cid: UUID, body: Message):
    agent.chat(engine, uid, cid, body.text)
    return {"ok": True}


@app.post("/api/chats/{cid}/controls")
def control(uid: User, cid: UUID, body: Control):
    action = body.action
    labels = {"more": f"Покажи ещё {body.count}", "compare": "Сравни вина",
              "similar": f"Похожие на №{body.index}", "reset": "Сбросить условия",
              "choose": "Выбери сам", "relax": f"Снять ограничение на {RELAX.get(body.field, '')}"}

    def resolve(conn, state):
        last = conn.exec_driver_sql("SELECT max(id) FROM messages WHERE conversation_id=%(cid)s",
                                    {"cid": str(cid)}).scalar_one()
        if last != body.last_id:
            raise HTTPException(409, "Подборка обновилась. Откройте диалог заново.")
        if action == "relax":
            if body.field not in RELAX or body.field not in state.get("options", {}):
                raise HTTPException(400, "Это ограничение сейчас недоступно.")
            return Decision(action="update", clear=[body.field])
        if action == "similar":
            if body.index > len(state.get("cards", [])):
                raise HTTPException(400, "Вина с таким номером нет.")
            return Decision(action=action, refs=[body.index])
        return Decision(action=action, limit=body.count if action == "more" else None)

    agent.chat(engine, uid, cid, labels[action], control=resolve)
    return {"ok": True}


@app.post("/api/chats/{cid}/ratings")
def rate(uid: User, cid: UUID, body: Rating):
    # Даже у старой карточки получатель определяется из сохранённой выдачи.
    with engine.connect() as conn:
        cards = conn.exec_driver_sql("""
            SELECT m.recommendations FROM messages m
            JOIN conversations c ON c.id=m.conversation_id
            WHERE c.user_id=%(uid)s AND c.id=%(cid)s AND m.id=%(mid)s AND m.role='assistant'
        """, {"uid": str(uid), "cid": str(cid), "mid": body.message_id}).scalar_one_or_none()
    wine = next((w for w in cards or [] if w["slug"] == body.slug), None)
    if wine is None:
        raise HTTPException(404, "Карточка не найдена в диалоге.")
    if wine.get("recipient") != "self":
        raise HTTPException(400, "Личные оценки доступны в новых подборках для себя.")
    record(engine, uid, body.action, body.slug, reason=body.reason or None)
    return {"ok": True}
