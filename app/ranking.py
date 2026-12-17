"""Оценка подходящих вин и выбор разнообразных результатов."""
import math
import re
from statistics import fmean

from .profile import personal_score

WEIGHTS = {"F": 30, "T": 25, "S": 20, "P": 15, "C": 5, "R": 5}



def intensity(features, field):
    value = (features.get(field) or {}).get("score")
    return value if type(value) is int and 1 <= value <= 5 else None


def taste_score(query, features, description=None):
    scores, evidence = [], []
    for field, target in (("tannin_intensity", query.tannin_min or query.tannin_max),
                          ("acidity", query.acidity), ("body", query.body)):
        if target is None:
            continue
        value = intensity(features, field)
        if value is None:
            if field == "tannin_intensity":
                evidence.append("В описании нет оценки терпкости.")
            continue
        level = features[field]
        if field == "tannin_intensity":
            low, high = query.tannin_min or 1, query.tannin_max or 5
            gap = max(low - value, value - high, 0)
            distance = 0 if not gap else min(4, 2 + gap)
        else:
            distance = abs(value - target)
        scores.append(1 - distance / 4)
        if field == "tannin_intensity":
            quote = level.get("evidence") or ""
            # В старых профилях цитата могла заканчиваться на «танинной».
            if re.search(r"\bтан{1,2}инн(?:ой|ая|ую)$", quote, re.I):
                full = re.search(re.escape(quote) + r"\s+(?:структур|терпкост)\w+", description or "", re.I)
                quote = full[0] if full else ""
            evidence.append(f"Терпкость {value}/5" + (f" — «{quote}»" if quote else ""))
        elif level.get("evidence"):
            evidence.append(f"В описании «{level['evidence']}»")
    return (fmean(scores) if scores else None), evidence


def components(wine, query, profile=None):
    parts, reasons = {}, []
    if query.food:
        matched = query.food in wine["food_pairings"]
        parts["F"] = float(matched)
        reasons.append(f"Сочетание «{query.food}» " + ("есть в карточке" if matched else "не указано"))
    features = (wine["taste_profile"] or {}).get("features") or {}
    taste, evidence = taste_score(query, features, wine.get("description"))
    reasons.extend(evidence)
    if taste is not None:
        parts["T"] = taste
    similarity = wine["similarity"]
    if similarity is not None and math.isfinite(similarity):
        parts["S"] = max(0.0, min(1.0, similarity))
    if profile and query.recipient in (None, "self"):
        score, matches = personal_score(wine, profile)
        if score is not None:
            parts["P"] = score
            reasons.extend(matches)
    occasion = query.occasion or ("подарок" if query.recipient == "gift" else "")
    if occasion:
        matched = occasion.casefold() in (wine["description"] or "").casefold()
        parts["C"] = float(matched)
        if matched:
            reasons.append("В описании упоминается похожий повод или сезон")
    ratings = [float(wine[k]) for k in ("user_rating", "guide_rating") if wine[k] is not None]
    if ratings:
        parts["R"] = fmean(ratings) / 5
    return parts, reasons


def final_score(wine):
    """Баллы с поправкой на уже выбранные вина, в том числе для старых карточек."""
    if wine["score"] is None:
        return None
    return round(wine["score"] - wine["penalty"], 2)


def rank(wines, query, limit=3, *, profile=None):
    """Одинаковый знаменатель для кандидатов, неизвестные свойства не считаем совпадением."""
    if limit < 1:
        raise ValueError("Количество результатов должно быть положительным.")
    pool = []
    for wine in wines:
        parts, reasons = components(wine, query, profile)
        pool.append(dict(wine, parts=parts, reasons=reasons))
    active = {k: weight for k, weight in WEIGHTS.items() if any(k in w["parts"] for w in pool)}
    # Средняя оценка группы для пропущенного рейтинга, нейтральное значение для вкуса.
    ratings = [w["parts"]["R"] for w in pool if "R" in w["parts"]]
    defaults = {"P": 0.5, "T": 0.5, "S": 0, "R": fmean(ratings) if ratings else 0}
    total = sum(active.values())
    for wine in pool:
        value = sum(weight * wine["parts"].get(k, defaults.get(k, 0)) for k, weight in active.items())
        wine["score"] = round(100 * value / total, 2) if total else None
        wine["missing"] = sorted(active.keys() - wine["parts"].keys())

    selected, wineries, grapes = [], set(), set()
    for _ in range(min(limit, len(pool))):
        for wine in pool:
            penalty = 3 if wine["winery"] in wineries else 0
            if grapes.intersection(wine["grape_varieties"]):
                penalty += 1
            wine["penalty"] = penalty
        best = min(pool, key=lambda w: (-final_score(w) if w["score"] is not None else w["penalty"],
                                         -len(w["parts"]), w["slug"]))
        selected.append(best)
        wineries.add(best["winery"])
        grapes.update(best["grape_varieties"])
        pool.remove(best)
    return selected
