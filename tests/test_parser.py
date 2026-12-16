import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pipeline.collect import build, sync
from pipeline.transform import project, temperature
from pipeline.parser import BASE, parse_card, parse_listing, parse_sitemap


def nuxt(data):
    return '<script id="__NUXT_DATA__">' + json.dumps(data) + '</script>'


def card(slug):
    # Две разные страницы с одним названием, ссылка 8 повторяется.
    return nuxt([
        ["ShallowReactive", 1], {"data": 2}, ["ShallowReactive", 3],
        {"wine-" + slug: 4}, {"wine": 5, "similarWines": 15},
        {"slug": 6, "title": 7, "description": 8, "category": 9,
         "alcohol": 11, "dishes": 12, "temperature": 14, "publicRating": -1},
        slug, "Красное 2023", "Ягоды", {"name": 10}, "Красное сухое",
        12, [13], {"name": 8}, "16–18", [16], {"slug": 17}, "similar",
    ])


def listing():
    return nuxt([["ShallowReactive", 1], {"data": 2}, ["Reactive", 3],
                 {"key": 4}, {"totalItems": 5, "itemsPerPage": 5,
                              "totalPages": 6, "items": 7},
                 2, 1, [8, 9], {"slug": 10}, {"slug": 11}, "a", "b"])


def sitemap(slugs):
    return ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' +
            ''.join(f'<url><loc>{BASE}/{s}</loc></url>' for s in slugs) +
            '</urlset>')


def raw():
    return {"source": parse_sitemap(sitemap(["a"]))[0], "wine": parse_card(card("a"), "a")}


class ParserTests(unittest.TestCase):
    def test_sitemap_deduplicates_urls(self):
        rows = parse_sitemap(sitemap(["a", "b", "a"]))
        self.assertEqual(["a", "b"], [r["slug"] for r in rows])

    def test_bad_path_rejected(self):
        with self.assertRaises(ValueError):
            parse_sitemap(sitemap(["../other"]))

    def test_listing(self):
        self.assertEqual(parse_listing(listing())["totalItems"], 2)

    def test_wrong_page(self):
        with self.assertRaises(ValueError):
            parse_card(card("x"), "a")
        with self.assertRaises(ValueError):
            parse_card("<html>Подождите</html>", "a")

    def test_projection(self):
        row = project(raw())
        self.assertNotIn("category", row)
        self.assertEqual(row["color"], "красное")
        self.assertEqual(row["sweetness"], "сухое")
        self.assertEqual(len(row), 17)
        self.assertIsNone(row["user_rating"])
        self.assertEqual(row["food_pairings"], ["Ягоды"])
        self.assertNotIn("similar_wines", row)
        self.assertEqual(row["alcohol_max"], 12)

    def test_ratings_are_separate(self):
        r = raw()
        r["wine"].update(rating=4.37, publicRating=5)
        self.assertEqual(project(r)["guide_rating"], 4.37)
        self.assertEqual(project(r)["user_rating"], 5)

    def test_temperature(self):
        self.assertEqual(temperature("16"), (16, 16))
        self.assertEqual(temperature("8 – 10 °C"), (8, 10))
        self.assertEqual(temperature(None), (None, None))

    def test_anomalies_kept_in_raw(self):
        r = raw()
        r["wine"].update(alcohol=135, temperature="14-10")
        row = project(r)
        self.assertIsNone(row["alcohol_min"])
        self.assertIsNone(row["serving_temp_min"])
        self.assertNotIn("quality_flags", row)
        self.assertEqual(r["wine"]["alcohol"], 135)

    def test_skip_unrelated_references(self):
        html = card("a").replace('"similarWines": 15', '"similarWines": 999999')
        html = html.replace('"title": 7', '"title": 7, "image": 999999, "color": 999999')
        wine = parse_card(html, "a")
        self.assertEqual(wine["title"], "Красное 2023")
        self.assertFalse({"image", "similarWines", "color"} & wine.keys())


@patch("pipeline.collect.catalog")
@patch("pipeline.collect.download")
class SyncTests(unittest.TestCase):
    def test_resume_and_update(self, download, catalog):
        sites = parse_sitemap(sitemap(["a", "b"]))
        catalog.return_value = sites

        def result(site):
            slug = site["slug"]
            return {"source": site, "wine": parse_card(card(slug), slug)}

        def fail_b(site):
            if site["slug"] == "b":
                raise OSError("test")
            return result(site)

        with TemporaryDirectory() as tmp, patch("builtins.print"):
            d = Path(tmp)
            download.side_effect = fail_b
            with self.assertRaises(RuntimeError):
                sync(d)
            with (d / "download.part").open("ab") as log:
                log.write(b'{"broken":')
            download.reset_mock()
            download.side_effect = result
            sync(d)
            download.assert_called_once_with(sites[1])
            build(d)
            build(d, verify=True)
            self.assertEqual(len(list(d.iterdir())), 2)
            download.reset_mock()
            sync(d)
            download.assert_not_called()
            sites[0]["lastmod"] = "changed"
            sync(d)
            download.assert_called_once_with(sites[0])
            # lastmod влияет на перезагрузку, но отсутствует в выгрузке.
            build(d, verify=True)
            (d / "wines.json").write_text("[]", encoding="utf-8")
            with self.assertRaises(ValueError):
                build(d, verify=True)
            build(d)
            build(d, verify=True)
            download.reset_mock()
            sync(d, refresh=True)
            self.assertEqual(download.call_count, 2)

    def test_keep_previous_data(self, download, catalog):
        catalog.return_value = [raw()["source"]]
        download.return_value = raw()
        with TemporaryDirectory() as tmp, patch("builtins.print"):
            d = Path(tmp)
            sync(d)
            build(d)
            download.side_effect = OSError("test")
            with self.assertRaises(RuntimeError):
                sync(d, refresh=True)
            build(d, verify=True)
