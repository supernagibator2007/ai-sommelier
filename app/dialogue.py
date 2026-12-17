"""Один ход подбора. Номера относятся к последней показанной подборке."""
from decimal import Decimal

from .llm import Decision, Query, interpret
from .personalization import load_profile, record
from .recommend import RELAX, canonical, normalize, recommend, score_label


CARD_ACTIONS = {"like", "dislike", "favorite", "unfavorite", "explain", "compare", "similar"}
PARTS = {"F": "блюдо", "T": "вкус", "S": "сходство", "P": "профиль",
         "C": "контекст", "R": "рейтинг"}


def merge(previous, change, clear=()):
    """Сначала явное снятие, затем дополнения. Текст реплики здесь не нужен."""
    values = {k: v for k, v in previous.items() if k not in clear}
    new = change.model_dump(exclude_none=True, exclude_defaults=True)
    if "food" not in values:
        values.pop("food_required", None)
    for field in ("semantic_query", "avoid_query"):
        if field in new and field in values:
            new[field] = ", ".join(dict.fromkeys([values[field], new[field]]))
    # При явной смене выбора убираем только взаимоисключающие условия.
    for field, negative in (("region", "exclude_regions"), ("color", "exclude_colors"),
                            ("grapes", "exclude_grapes")):
        blocked = list(dict.fromkeys(values.get(negative, []) + new.pop(negative, [])))
        if field in new:
            target = new[field] if field == "grapes" else [new[field]]
            allowed = {normalize(canonical(x)) for x in target}
            blocked = [x for x in blocked if normalize(canonical(x)) not in allowed]
        elif field in values and blocked:
            banned = {normalize(canonical(x)) for x in blocked}
            if field == "grapes":
                values[field] = [x for x in values[field] if normalize(canonical(x)) not in banned]
            elif normalize(canonical(values[field])) in banned:
                values.pop(field)
        if blocked:
            values[negative] = blocked
        else:
            values.pop(negative, None)
    # При повторном указании того же блюда можно смягчить прежнее требование.
    # False исключается из new как значение по умолчанию.
    if "food" in new:
        values.pop("food_required", None)
    if "tannin_min" in new or "tannin_max" in new:
        values.pop("tannin_max", None)
        values.pop("tannin_min", None)
    values.update(new)
    return Query.model_validate(values)


def snapshot(wine):
    fields = ("slug", "name", "winery", "region", "color", "sweetness", "grape_varieties",
              "source_url", "in_stock", "source", "score", "parts", "reasons", "penalty")
    data = {k: wine[k] for k in fields}
    data["price"] = str(wine["price"]) if wine["price"] is not None else None
    return data


def describe(wine, index, *, details=False):
    price = f"{wine['price']} ₽" if wine["price"] is not None else "цена неизвестна"
    stock = {True: "в наличии", False: "нет в наличии", None: "наличие неизвестно"}[wine["in_stock"]]
    style = f"{wine['color']} {wine['sweetness']}"
    lines = [f"{index}. {wine['name']} · {wine['winery']} · {wine['region']}",
             f"{style} · {price} · {stock}"]
    if wine["grape_varieties"]:
        lines.append(", ".join(wine["grape_varieties"]))
    lines.append(score_label(wine))
    if details:
        lines.extend(wine["reasons"])
        if "S" in wine["parts"]:
            lines.append("При подборе учитывалась смысловая близость к запросу или выбранному вину.")
        if "R" in wine["parts"]:
            lines.append(f"Средняя доступная оценка в каталоге — {5*wine['parts']['R']:.2f} из 5.")
        lines.append(" · ".join(f"{PARTS[k]} {v:.2f}" for k, v in wine["parts"].items()))
    else:
        lines.extend(wine["reasons"][:2])
    if wine["source"] in ("offers.csv", "offers_test.csv"):
        lines.append("В комплектном CSV цены и остатки тестовые.")
    lines.append(wine["source_url"])
    return "\n".join(line for line in lines if line)


def explain_wines(cards, refs, compare):
    lines = ["По данным последней подборки"]
    if compare and all(cards[i-1]["price"] is not None for i in refs):
        prices = {i: Decimal(cards[i-1]["price"]) for i in refs}
        low, high = min(prices, key=prices.get), max(prices, key=prices.get)
        if prices[high] != prices[low]:
            lines.append(f"№{low} дешевле №{high} на {prices[high]-prices[low]} ₽.")
        else:
            lines.append("У выбранных вин одинаковая цена.")
    for i in refs:
        wine = cards[i-1]
        lines.append(describe(wine, i, details=True))
    return "\n\n".join(lines)


def cheaper(query, cards):
    prices = [Decimal(w["price"]) for w in cards if w["price"] is not None]
    if not prices:
        raise ValueError("Уточните максимальную цену в рублях.")
    ceiling = min(prices) - Decimal("0.01")
    if query.max_price is not None:
        ceiling = min(ceiling, Decimal(str(query.max_price)))
    if ceiling <= 0 or ceiling < Decimal(str(query.min_price or 0)):
        raise ValueError("Дешевле в заданном диапазоне не получится. Какой бюджет выбрать?")
    return Query.model_validate({**query.model_dump(), "max_price": float(ceiling)})


def turn(engine, conn, user_id, context, message, *, plan=None):
    state = dict(context)
    cards = state.get("cards", [])
    previous = state.get("filters", {})
    recipient = previous.get("recipient", "self")

    def reply(content, results=None):
        return state, content, results or []

    # Локальные команды интерфейса доступны и без работающей модели.
    commands = {"/reset": "reset", "/help": "help"}
    command = commands.get(message.strip())
    if plan is None:
        plan = Decision(action=command) if command else interpret(message, state)
    action, refs = plan.action, plan.refs
    if action == "help":
        return reply("Опишите пожелания своими словами. Можно уточнять вкус, менять условия, "
                     "сравнивать вина, просить объяснения и оценивать рекомендации. "
                     "По умолчанию показываю до трёх вин. Можно попросить «Покажи ещё 10 вариантов». "
                     "Команды: /reset, /new, /exit.")
    if action == "out_of_scope":
        return reply("Я помогаю с выбором вина из каталога. Что подобрать?")
    if action == "clarify":
        question = plan.question or "Уточните, что вы хотите изменить или узнать."
        state["last_question"] = {"message": message, "question": question}
        if plan.limit is not None:
            state["pending_limit"] = plan.limit
        return reply(question)
    if action == "cancel":
        state.pop("pending", None)
        state.pop("last_question", None)
        state.pop("pending_limit", None)
        return reply("Ничего не меняю.")
    if action == "reset":
        if not plan.changes.model_dump(exclude_defaults=True, exclude_none=True):
            return {}, "Условия подбора сброшены. Какое вино подобрать?", []
        state, previous, cards = {}, {}, []
        action = "update"

    pending = state.pop("pending", None)
    state.pop("last_question", None)
    reason = message
    if action == "resolve" or (isinstance(pending, dict) and pending.get("action") == action
                               and refs and not plan.changes.model_dump(exclude_defaults=True, exclude_none=True)):
        if not isinstance(pending, dict) or pending.get("action") not in CARD_ACTIONS:
            return reply("Уточните, что нужно сделать с выбранным вином.")
        action, reason = pending["action"], pending["message"]
        plan = Decision(action=action, refs=refs, changes=pending.get("changes", {}),
                        limit=pending.get("limit"))
    if action == "preference":
        if recipient != "self":
            return reply("Сейчас выбираем для других. Перейдите к подбору для себя, чтобы изменить профиль.")
        record(engine, user_id, action, reason=message, connection=conn, traits=plan.changes)
        return reply("Предпочтение сохранено. Оно будет учтено в следующем личном подборе.")

    if action in CARD_ACTIONS:
        if not cards:
            return reply("Сначала подберём вина. Что вам нравится или к какому блюду выбираете?")
        if action == "compare" and not refs:
            refs = list(range(1, len(cards) + 1))
        if not refs and len(cards) == 1:
            refs = [1]
        if (not refs or any(i < 1 or i > len(cards) for i in refs)
                or (action != "compare" and len(refs) != 1)):
            state["pending"] = {"action": action, "message": reason, "limit": plan.limit,
                                "changes": plan.changes.model_dump(exclude_defaults=True, exclude_none=True)}
            return reply(f"Уточните номер вина из последней подборки, от 1 до {len(cards)}.")
        if action in ("compare", "explain"):
            if action == "compare" and len(refs) < 2:
                return reply("Для сравнения назовите два номера из одной подборки.")
            return reply(explain_wines(cards, refs, action == "compare"))
        wine = cards[refs[0]-1]
        if action != "similar":
            if recipient != "self" and action in ("favorite", "unfavorite"):
                return reply("Избранное доступно при подборе для себя.")
            record(engine, user_id, action, wine["slug"], reason=reason, recipient=recipient,
                   connection=conn, traits=plan.changes)
            verb = {"like": "Лайк", "dislike": "Дизлайк", "favorite": "Добавлено в избранное",
                    "unfavorite": "Удалено из избранного"}[action]
            note = ("Личный профиль обновлён." if recipient == "self"
                    else "Оценка сохранена в истории. Ваш личный профиль не изменился.")
            return reply(f"{verb} — {wine['name']}. {note}")

    more, similar, choose = action == "more", action == "similar", action == "choose"
    if more and not cards:
        return reply("Пока нет подборки. Укажите пожелания или доверьте выбор мне.")
    if similar and (plan.clear or plan.changes.model_dump(exclude_defaults=True, exclude_none=True)):
        return reply("Сначала укажите новые условия отдельным сообщением, затем выберите образец из новой подборки.")
    if more or similar:
        query = Query.model_validate(previous)
    else:
        query = merge(previous, plan.changes, plan.clear)
        if action == "cheaper":
            query = cheaper(query, cards)
        if action == "update" and cards and plan.limit is None and query == Query.model_validate(previous):
            return reply("Не понял, что изменить или пояснить. Уточните пожелание или вопрос о вине.")
    # Количество относится к одной выдаче и переживает только уточняющие вопросы.
    pending_limit = state.pop("pending_limit", None)
    limit = plan.limit or pending_limit
    data = query.model_dump(exclude_defaults=True, exclude_none=True)
    state["filters"] = data
    questions = state.get("questions", 0)
    if not (choose or more or similar) and questions < 2:
        taste = any(k in data for k in ("food", "semantic_query", "avoid_query", "color", "sweetness", "grapes",
                                         "region", "body", "acidity", "tannin_min", "tannin_max", "occasion"))
        question = None
        if not taste and query.recipient in ("gift", "other"):
            question = "Какие вина нравятся получателю? Можно назвать цвет или вкус."
        elif not taste and (query.recipient == "group" or not load_profile(conn, user_id)):
            question = "Какое вино предпочитаете или к какому блюду подбираем?"
        if question:
            if questions:
                question = "Назовите цвет, блюдо или пару слов о вкусе."
            state["questions"] = questions + 1
            state.pop("cards", None)
            state["last_question"] = question
            if limit is not None:
                state["pending_limit"] = limit
            return reply(question + " Можно написать «выбери сам».")
    anchor = cards[refs[0]-1]["slug"] if similar else state.get("anchor") if more else None
    seen = []
    if more or similar:
        seen = state.get("seen") or [w["slug"] for w in cards]
    result = recommend(engine, query, limit=limit or 3, user_id=user_id, connection=conn,
                       exclude=seen, similar_to=anchor)
    wines = [dict(snapshot(w), recipient=query.recipient or "self") for w in result["wines"]]
    notes = list(result["notes"])
    if not wines and (more or similar):
        return reply("Других вариантов по этим условиям нет. Последняя подборка сохранена.")
    state.update(cards=wines, seen=seen + [w["slug"] for w in wines], anchor=anchor,
                 questions=0, options=result["relax"])
    if not wines:
        lines = ["Совпадений нет. Условия сохранены."]
        for field, count in result["relax"].items():
            lines.append(f"Снять ограничение на {RELAX[field]} — вариантов: {count}.")
        if result["relax"]:
            lines.append("Какое условие убрать? Бюджет сохранится.")
        return reply("\n".join(lines + notes))
    title = f"Подходящих вариантов: {result['count']}. Показываю {len(wines)}."
    if query.semantic_query:
        title += f" Ищу по описанию: {query.semantic_query}."
    if query.avoid_query:
        title += f" Менее желательны: {query.avoid_query}."
    if query.food:
        mode = "обязательное условие" if query.food_required else "пожелание"
        title += f" Сочетание «{query.food}» — {mode}."
    if query.max_price is not None:
        ceiling = format(Decimal(str(query.max_price)).normalize(), "f")
        title += f" Бюджет до {ceiling} ₽."
    return reply("\n\n".join([title, *(describe(w, i) for i, w in enumerate(wines, 1)), *notes]), wines)
