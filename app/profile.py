"""Расчёт личных предпочтений по истории собственных оценок."""
import json
import math
import re
from collections import defaultdict

AXES = {"acidity": "кислотность", "tannin_intensity": "танинность", "body": "плотность"}
COLORS = ("белое", "красное", "розовое", "оранжевое")
STYLES = ("сухое", "полусухое", "полусладкое", "сладкое", "экстра брют", "брют")


def legacy_preference(text, *, dislike=False):
    """Только старые записи без сохранённого разбора. Новые реплики сюда не поступают."""
    text = " ".join((text or "").casefold().replace("ё", "е").split())
    negative = dislike or bool(re.search(r"\b(?:не люблю|не нравится|избегаю|без|слишком)\b", text))
    sign = -1 if negative else 1
    signals = {}
    for axis, options in (("color", COLORS), ("sweetness", STYLES)):
        for value in options:
            if re.search(r"\b" + value + r"\b", text):
                signals[(axis, value)] = sign
                if value == "экстра брют":
                    break
    for axis, pattern, direction in (
        ("acidity", r"кисл", 1), ("tannin_intensity", r"терпк|таннин|танин", 1),
        ("body", r"плотн|тяжел|полнотел", 1), ("body", r"легк", -1),
    ):
        if re.search(r"\b(?:" + pattern + ")", text):
            low = re.search(r"\b(?:низк|слаб|мало)\w*\s+(?:" + pattern + ")", text)
            signals[("levels", axis)] = sign * direction * (-1 if low else 1)
    if dislike and re.search(r"\bслишком слад", text):
        signals.update({("sweetness", value): -1 for value in ("сладкое", "полусладкое")})
    return signals


def attributes(query):
    """Перевод уже разобранных моделью предпочтений в сигналы для ранжирования."""
    result = {}
    for axis in ("color", "sweetness", "region"):
        label = getattr(query, axis)
        if label:
            result[axis, label] = 1
    for grape in query.grapes:
        result["grapes", grape] = 1
    for axis, labels in (("color", query.exclude_colors), ("region", query.exclude_regions),
                         ("grapes", query.exclude_grapes)):
        for label in labels:
            result[axis, label] = -1
    for axis, value in (("acidity", query.acidity), ("body", query.body),
                        ("tannin_intensity", query.tannin_min or query.tannin_max)):
        if value is not None and value != 3:
            result["levels", axis] = 1 if value > 3 else -1
    for text, direction in ((query.semantic_query, 1), (query.avoid_query, -1)):
        if text:
            result["descriptors", text] = direction
    return result


_REASON_PREFIX = '{"v": 1,'


def pack_reason(text, signals):
    """Версионированное содержимое feedback.reason без изменения схемы PostgreSQL."""
    return json.dumps({"v": 1, "text": text, "traits": [[a, b, d] for (a, b), d in signals.items()]},
                      ensure_ascii=False)


def unpack_reason(text, *, dislike=False):
    if text and text.startswith(_REASON_PREFIX):
        try:
            row = json.loads(text)
            return row["text"], {(a, b): d for a, b, d in row["traits"]}
        except (ValueError, KeyError, TypeError):
            pass
    return text, legacy_preference(text, dislike=dislike)


def levels(wine):
    features = (wine.get("taste_profile") or {}).get("features") or {}
    for axis in AXES:
        score = (features.get(axis) or {}).get("score")
        if type(score) is int and 1 <= score <= 5:
            yield axis, (score - 3) / 2


def build_profile(events, favorites):
    """События отсортированы от старых к новым. Состояние воспроизводимо из БД."""
    reactions, views, explicit = {}, {}, {}
    for event in events:
        if event["recipient"] != "self":
            continue
        action = event["action"]
        if action == "preference":
            explicit.update(unpack_reason(event["reason"])[1])
        elif action == "view":
            views[event["slug"]] = event
        elif action in ("like", "dislike"):
            reactions[event["slug"]] = event
    saved = {w["slug"]: w for w in favorites}
    signals = defaultdict(float)
    disliked = []
    for slug, wine in {**views, **saved, **reactions}.items():
        action = reactions.get(slug, {}).get("action")
        if action == "dislike":
            disliked.append(slug)
            for key, sign in unpack_reason(wine["reason"], dislike=True)[1].items():
                signals[key] += 2 * sign
            continue
        if action == "like" and (wine.get("reason") or "").startswith(_REASON_PREFIX):
            for key, sign in unpack_reason(wine["reason"])[1].items():
                signals[key] += sign
        weight = 1 if action == "like" else 0.7 if slug in saved else 0.1
        for key in ("color", "sweetness", "region"):
            signals[(key, wine[key])] += weight
        grapes = wine["grape_varieties"]
        for grape in grapes:
            signals[("grapes", grape)] += weight / len(grapes)
        for key, value in levels(wine):
            signals[("levels", key)] += weight * value
    for key, sign in explicit.items():
        signals[key] = 3 * sign
    profile = {}
    for (axis, label), strength in signals.items():
        if abs(strength) > 1e-6:
            profile.setdefault(axis, {})[label] = round(strength, 4)
    if disliked:
        profile["disliked"] = sorted(disliked)
    return profile


def personal_score(wine, profile):
    """Личные совпадения с ограниченным влиянием каждой характеристики."""
    terms = []
    for key, factor in (("color", 0.7), ("sweetness", 1), ("region", 0.3)):
        value = wine.get(key)
        strength = profile.get(key, {}).get(value, 0)
        if strength:
            terms.append((factor * math.tanh(strength), value))
    grapes = wine.get("grape_varieties") or []
    for grape in grapes:
        strength = profile.get("grapes", {}).get(grape, 0)
        if strength:
            terms.append((math.tanh(strength) / len(grapes), grape))
    for axis, value in levels(wine):
        strength = profile.get("levels", {}).get(axis, 0)
        if strength and value:
            terms.append((math.tanh(strength) * value, f"{AXES[axis]} {int(3 + 2*value)}/5"))
    if not terms:
        return None, []
    score = 0.5 + 0.5 * math.tanh(sum(t for t, _ in terms) / 2)
    terms.sort(key=lambda t: -abs(t[0]))
    reasons = [("Совпадает с профилем" if t > 0 else "Расходится с профилем") + f" — {label}"
               for t, label in terms[:3]]
    return score, reasons
