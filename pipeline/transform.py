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


def names(items):
    return [item["name"] for item in (items or []) if item.get("name")]


def project(raw):
    w = raw["wine"]
    site = raw["source"]
    if w["slug"] != site["slug"] or BASE + "/" + w["slug"] != site["url"]:
        raise ValueError(f"Карточка не соответствует URL {site['url']}")
    category = (w.get("category") or {}).get("name")
    category_match = CATEGORY.fullmatch(" ".join((category or "").split()).lower())
    producer = w.get("manufacturer") or {}
    region = w.get("region") or {}
    image = w.get("image") or {}
    low, high = temperature(w.get("temperature"))
    description = w.get("description")
    tech = re.search(
        r"(?:^|\n)\s*Технология производства\s*:\s*(.+?)(?=\n\s*\n|\Z)",
        description or "", re.I | re.S,
    )
    years = re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", w["title"])
    alcohol = w.get("alcohol")
    max_alcohol = w.get("alcoholMax", alcohol)
    flags = []
    if alcohol is not None and not 0 <= alcohol <= max_alcohol <= 100:
        alcohol = max_alcohol = None
        flags.append("invalid_alcohol")
    if w.get("temperature") and (low is None or high < low):
        low = high = None
        flags.append("invalid_temperature")
    if not category_match:
        flags.append("unknown_category")
    return {
        "slug": w["slug"],
        "source_url": site["url"],
        "source_lastmod": site["lastmod"],
        "fetched_at": raw["fetched_at"],
        "name": w["title"],
        "winery": producer.get("name"),
        "winery_slug": producer.get("slug"),
        "region": region.get("name"),
        "region_slug": region.get("slug"),
        "grape_varieties": names(w.get("grapes")),
        "category": category,
        "color": category_match[1] if category_match else None,
        "sweetness": category_match[2] if category_match else None,
        "color_description": w.get("color"),
        "alcohol_min": alcohol,
        "alcohol_max": max_alcohol,
        "serving_temp_raw": w.get("temperature"),
        "serving_temp_min": low,
        "serving_temp_max": high,
        "food_pairings": names(w.get("dishes")),
        "user_rating": w.get("publicRating"),
        "guide_rating": w.get("rating"),
        "image_url": site.get("image_url"),
        "image_path": image.get("url"),
        "image_alt": image.get("altText"),
        "description": description,
        "production_technology": tech[1].strip() if tech else None,
        "year_in_title": int(years[0]) if len(years) == 1 else None,
        "quality_flags": flags,
        "similar_wines": [v["slug"] for v in raw["similarWines"] if v.get("slug")],
    }
