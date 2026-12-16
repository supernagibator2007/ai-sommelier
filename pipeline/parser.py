"""Чтение XML-карты сайта и встроенного графа данных Nuxt 3."""
import json
import re
import threading
import time
from xml.etree import ElementTree

BASE = "https://vino-svoe.ru/wines"
SITEMAP = "https://vino-svoe.ru/wines-sitemap.xml"
LINK = re.compile(re.escape(BASE) + r"/([a-zA-Z0-9_-]+)")
NUXT = re.compile(
    r"""<script\b[^>]*\bid=["']__NUXT_DATA__["'][^>]*>(.*?)</script>""",
    re.S | re.I,
)


def parse_sitemap(xml):
    root = ElementTree.fromstring(xml)
    rows = {}
    for entry in root.findall("{*}url"):
        url = entry.findtext("{*}loc", "").strip()
        match = LINK.fullmatch(url)
        if not match:
            raise ValueError(f"Неожиданный адрес в карте вин: {url}")
        image = entry.find("{*}image")
        rows[url] = {
            "slug": match[1],
            "url": url,
            "lastmod": entry.findtext("{*}lastmod"),
            "image_url": image.findtext("{*}loc") if image is not None else None,
        }
    if not rows:
        raise ValueError("Карта вин пуста")
    return list(rows.values())


def page_data(html):
    """В payload числа внутри структур указывают на индексы массива.

    Строки с JavaScript не исполняются. Разворачивается только ветка data.
    """
    match = NUXT.search(html)
    if not match:
        raise ValueError("В HTML нет __NUXT_DATA__")
    table = json.loads(match[1])

    def unwrap(i):
        if i < 0:
            return None
        obj = table[i]
        if isinstance(obj, list) and obj and isinstance(obj[0], str):
            if obj[0] in ("ShallowReactive", "Reactive", "ShallowRef", "Ref"):
                return unwrap(obj[1])
            raise ValueError(f"Неизвестный тип Nuxt {obj[0]}")
        return obj

    def decode(i):
        obj = unwrap(i)
        if isinstance(obj, dict):
            return {k: decode(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [decode(v) for v in obj]
        return obj

    return [decode(i) for i in unwrap(unwrap(0)["data"]).values()]


def parse_listing(html):
    for block in page_data(html):
        if isinstance(block, dict) and {"items", "totalItems", "totalPages"} <= block.keys():
            if not block["items"]:
                raise ValueError("Пустая страница выдачи")
            return block
    raise ValueError("В каталоге нет данных пагинации")


def parse_card(html, slug):
    for block in page_data(html):
        if not isinstance(block, dict) or not block.get("wine"):
            continue
        wine = block["wine"]
        if wine.get("slug") != slug:
            raise ValueError(f"Другая карточка вместо {slug}: {wine.get('slug')}")
        if not wine.get("title"):
            raise ValueError("В карточке нет названия")
        return {"wine": wine, "similarWines": block.get("similarWines") or []}
    raise ValueError(f"Карточка {slug} не найдена")


# Одна сессия на поток, интервал общий для всех потоков.
DELAY = 0.6
ATTEMPTS = 4
_local = threading.local()
_lock = threading.Lock()
_next = 0.0


def get(url, parse):
    import requests

    global _next
    if url not in (BASE, SITEMAP) and not LINK.fullmatch(url):
        raise ValueError(f"Вне каталога: {url}")
    if not hasattr(_local, "session"):
        _local.session = requests.Session()
        _local.session.headers["User-Agent"] = "WineCatalogStudy/1.0"
    for attempt in range(ATTEMPTS):
        with _lock:
            time.sleep(max(0, _next - time.monotonic()))
            _next = time.monotonic() + DELAY
        pause = 2 ** attempt
        try:
            response = _local.session.get(url, timeout=30, allow_redirects=False)
            if response.status_code in (429, 503):
                from urllib3.util.retry import Retry
                pause = max(pause, Retry().get_retry_after(response) or 0)
                with _lock:
                    _next = max(_next, time.monotonic() + pause)
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code} для {url}")
            return parse(response.content.decode("utf-8-sig"))
        except requests.exceptions.SSLError:
            raise
        except (requests.RequestException, ValueError, ElementTree.ParseError) as exc:
            if isinstance(exc, requests.HTTPError) and exc.response.status_code not in (
                408, 429, 500, 502, 503, 504
            ):
                raise
            if attempt + 1 == ATTEMPTS:
                raise
            time.sleep(pause)


def catalog():
    listing = get(BASE, parse_listing)
    sites = get(SITEMAP, parse_sitemap)
    known = {site["slug"] for site in sites}
    if len(known) != listing["totalItems"] or any(
        item["slug"] not in known for item in listing["items"]
    ):
        raise ValueError("Счётчик или первая страница не совпадают с картой вин")
    return sites


def download(site):
    from datetime import datetime, timezone

    card = get(site["url"], lambda html: parse_card(html, site["slug"]))
    return {"source": site, "fetched_at": datetime.now(timezone.utc).isoformat(), **card}
