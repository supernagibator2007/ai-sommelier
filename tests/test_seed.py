from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from app.database import ROOT
from pipeline.seed import import_offers, read_offers, read_wines


class SeedTests(unittest.TestCase):
    def csv(self, content):
        with TemporaryDirectory() as d:
            path = Path(d) / "offers.csv"
            path.write_text("wine_slug,price,stock_quantity\n" + content, encoding="utf-8-sig")
            return read_offers(path)

    def test_catalog(self):
        rows = read_wines(ROOT / "data/wines_clean.json")
        self.assertTrue(rows)
        self.assertEqual(len(rows), len({r["slug"] for r in rows}))

    def test_unknown_and_zero(self):
        a, b = self.csv("a,100.50,\nb,,0\n")
        self.assertIsNone(a["stock_quantity"])
        self.assertEqual(b["stock_quantity"], "0")
        self.assertIsNone(b["price"])

    def test_bad_rows(self):
        for line in ["", "a,,", "a,-2,1", "a,0,1", "a,1,-1", "a,1.001,2",
                     "a,3,2\na,1,1", "a,3,0,4", "a,1,1.5"]:
            with self.subTest(line=line), self.assertRaises(ValueError):
                self.csv(line)

    def test_unknown_slug_before_replace(self):
        db = Mock()
        db.scalars.return_value = ["a"]
        with self.assertRaises(ValueError):
            import_offers(db, self.csv("b,125,2"), "test.csv")
        db.execute.assert_not_called()
