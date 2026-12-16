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


def payload(html):
    """Значения в объектах Nuxt — ссылки на индексы общей таблицы."""
    match = NUXT.search(html)
    if not match:
        raise ValueError("В HTML нет __NUXT_DATA__")
    table = json.loads(match[1])

    def value(index):
        if index is None or index < 0:
            return None
        obj = table[index]
        if isinstance(obj, list) and obj and isinstance(obj[0], str):
            if obj[0] in ("ShallowReactive", "Reactive", "ShallowRef", "Ref"):
                return value(obj[1])
        return obj

    data = value(value(0)["data"])
    return value, (value(ref) for ref in data.values())


def parse_listing(html):
    value, blocks = payload(html)
    for block in blocks:
        if isinstance(block, dict) and {"items", "totalItems"} <= block.keys():
            ids = value(block["items"])
            if not ids:
                raise ValueError("Пустая страница выдачи")
            return {"totalItems": value(block["totalItems"]),
                    "slugs": [value(value(i)["slug"]) for i in ids]}
    raise ValueError("В каталоге нет списка вин")


def parse_card(html, slug):
    value, blocks = payload(html)

    def name(ref):
        return value((value(ref) or {}).get("name"))

    for block in blocks:
        if not isinstance(block, dict) or "wine" not in block:
            continue
        wine = value(block["wine"]) or {}
        if value(wine.get("slug")) != slug or not value(wine.get("title")):
            raise ValueError(f"Карточка не соответствует адресу: {slug}")

        # Вложенные объекты раскрываем только до названия.
        fields = ("title", "description", "alcohol", "alcoholMax",
                  "temperature", "publicRating", "rating")
        result = {key: value(wine[key]) for key in fields if key in wine}
        for key in ("manufacturer", "region", "category"):
            result[key] = name(wine.get(key))
        for key in ("grapes", "dishes"):
            result[key] = [name(i) for i in value(wine.get(key)) or []]
        return result
    raise ValueError(f"Карточка {slug} не найдена")


ATTEMPTS = 5
_local = threading.local()


class Pace:
    """Общий интервал между стартами запросов, без блокировки на время HTTP."""
    def __init__(self):
        self.lock = threading.Lock()
        self.delay = 0.05
        self.next_start = 0.0
        self.successes = 0

    def wait(self):
        while True:
            with self.lock:
                now = time.monotonic()
                remaining = self.next_start - now
                if remaining <= 0:
                    self.next_start = now + self.delay
                    return
            time.sleep(remaining)

    def slow_down(self, pause):
        with self.lock:
            now = time.monotonic()
            # Несколько одновременных ответов 429 считаем одним эпизодом.
            if self.next_start <= now + self.delay:
                self.delay = min(2, self.delay * 2)
            self.next_start = max(self.next_start, now + pause)
            self.successes = 0
            print(f"Пауза {pause:.1f} с, интервал {self.delay:.2f} с", flush=True)

    def success(self):
        with self.lock:
            self.successes += 1
            if self.successes >= 20:
                self.delay = max(0.05, self.delay * 0.75)
                self.successes = 0


pace = Pace()


def get(url, parse):
    import requests
    from urllib3.util.retry import Retry
    from urllib3.exceptions import InvalidHeader

    if url not in (BASE, SITEMAP) and not LINK.fullmatch(url):
        raise ValueError(f"Вне каталога: {url}")
    if not hasattr(_local, "session"):
        _local.session = requests.Session()
        _local.session.headers["User-Agent"] = "WineCatalogStudy/1.0"
    for attempt in range(ATTEMPTS):
        pace.wait()
        pause = 2 ** attempt
        try:
            response = _local.session.get(url, timeout=(8, 15), allow_redirects=False)
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code} для {url}")
            result = parse(response.content.decode("utf-8-sig"))
            pace.success()
            return result
        except requests.exceptions.SSLError:
            raise
        except (requests.RequestException, ValueError, ElementTree.ParseError) as exc:
            if isinstance(exc, requests.HTTPError):
                if exc.response.status_code not in (408, 429, 500, 502, 503, 504):
                    raise
                try:
                    pause = max(pause, Retry().get_retry_after(exc.response) or 0)
                except InvalidHeader:
                    pass
                pace.slow_down(pause)
            elif isinstance(exc, requests.RequestException):
                pace.slow_down(pause)
            elif attempt + 1 < ATTEMPTS:
                # Отдельная некорректная карточка не задерживает остальные.
                time.sleep(pause)
            if attempt + 1 == ATTEMPTS:
                raise


def catalog():
    listing = get(BASE, parse_listing)
    sites = get(SITEMAP, parse_sitemap)
    known = {site["slug"] for site in sites}
    if len(known) != listing["totalItems"] or any(
        slug not in known for slug in listing["slugs"]
    ):
        raise ValueError("Счётчик или первая страница не совпадают с картой вин")
    return sites


def download(site):
    wine = get(site["url"], lambda html: parse_card(html, site["slug"]))
    return {"source": site, "wine": wine}
