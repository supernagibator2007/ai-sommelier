"""Оценка подходящих вин и выбор разнообразных результатов."""
import math
import re
from statistics import fmean

from .profile import personal_score

WEIGHTS = {"F": 30, "T": 25, "S": 20, "P": 15, "C": 5, "R": 5}

# Совпадение повода с явным упоминанием в описании даёт небольшой бонус.
CONTEXT = (
    r"пикник|picnic", r"свидани|романтич|\bdate\b", r"праздни|торжеств|новый год|новогод|celebration",
    r"ужин|dinner", r"аперитив", r"барбекю|шашлык|грил|bbq", r"подар|gift",
    r"\bлетн|\bлето\b|summer", r"\bзим|winter", r"\bвесенн|\bвесн|spring", r"осенн|осень|autumn",
)


def taste_score(query, features):
    scores, evidence = [], []
    for field, target in (("acidity", query.acidity), ("body", query.body),
                          ("tannin_intensity", query.tannin_max)):
        if target is None:
            continue
        level = features.get(field) or {}
        value = level.get("score")
        if type(value) is not int or not 1 <= value <= 5:
            continue
        if field == "tannin_intensity":
            distance = 0 if value <= target else min(4, 2 + value - target)
        else:
            distance = abs(value - target)
        scores.append(1 - distance / 4)
        if level.get("evidence"):
            evidence.append(level["evidence"])
    return (fmean(scores) if scores else None), evidence


def components(wine, query, profile=None):
    parts, reasons = {}, []
    if query.food:
        matched = query.food in wine["food_pairings"]
        parts["F"] = float(matched)
        reasons.append(f"Сочетание «{query.food}» " + ("есть в карточке" if matched else "не указано"))
    features = (wine["taste_profile"] or {}).get("features") or {}
    taste, evidence = taste_score(query, features)
    if taste is not None:
        parts["T"] = taste
        reasons.extend(f"В описании «{item}»" for item in evidence)
    similarity = wine["similarity"]
    if similarity is not None and math.isfinite(similarity):
        parts["S"] = max(0.0, min(1.0, similarity))
    if profile and query.recipient in (None, "self"):
        score, matches = personal_score(wine, profile)
        if score is not None:
            parts["P"] = score
            reasons.extend(matches)
    occasion = query.occasion or ("подарок" if query.recipient == "gift" else "")
    patterns = [p for p in CONTEXT if re.search(p, occasion, re.I)]
    if patterns:
        matched = any(re.search(p, wine["description"] or "", re.I) for p in patterns)
        parts["C"] = float(matched)
        if matched:
            reasons.append("В описании упоминается похожий повод или сезон")
    ratings = [float(wine[k]) for k in ("user_rating", "guide_rating") if wine[k] is not None]
    if ratings:
        parts["R"] = fmean(ratings) / 5
    return parts, reasons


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
        best = min(pool, key=lambda w: (w["penalty"] - (w["score"] or 0),
                                         -len(w["parts"]), w["slug"]))
        selected.append(best)
        wineries.add(best["winery"])
        grapes.update(best["grape_varieties"])
        pool.remove(best)
    return selected
