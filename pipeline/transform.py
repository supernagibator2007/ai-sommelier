"""Проекция полей карточки в пригодную для анализа запись. Оригинал сохраняется отдельно."""
import re

from .parser import BASE

TEMP = re.compile(r"\s*(\d{1,2})(?:\s*[-–—−]\s*(\d{1,2}))?\s*(?:°\s*[CС]?)?\s*")
CATEGORY = re.compile(
    r"(белое|красное|оранжевое|розовое)\s+"
    r"(сухое|полусухое|сладкое|полусладкое|брют|экстра брют)", re.I
)


def temperature(text):
    match = TEMP.fullmatch(str(text))
    if not match:
        return None, None
    return int(match[1]), int(match[2] or match[1])


def project(raw):
    w, site = raw["wine"], raw["source"]
    if site["url"] != BASE + "/" + site["slug"]:
        raise ValueError("URL и slug не совпадают")
    category = CATEGORY.fullmatch(" ".join((w.get("category") or "").lower().split()))
    low, high = temperature(w.get("temperature"))
    if low is not None and low > high:
        low = high = None
    alcohol = w.get("alcohol")
    maximum = w.get("alcoholMax", alcohol)
    if alcohol is None or maximum is None or not 0 <= alcohol <= maximum <= 100:
        alcohol = maximum = None
    return {
        "slug": site["slug"],
        "source_url": site["url"],
        "name": w["title"],
        "winery": w["manufacturer"],
        "region": w["region"],
        "grape_varieties": [v for v in w["grapes"] if v],
        "color": category[1] if category else None,
        "sweetness": category[2] if category else None,
        "alcohol_min": alcohol,
        "alcohol_max": maximum,
        "serving_temp_min": low,
        "serving_temp_max": high,
        "food_pairings": [v for v in w["dishes"] if v],
        "user_rating": w.get("publicRating"),
        "guide_rating": w.get("rating"),
        "image_url": site.get("image_url"),
        "description": w.get("description"),
    }
