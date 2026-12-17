import io
import json
import unittest
from decimal import Decimal
from unittest.mock import MagicMock, patch

from app.llm import Query, parse_query
from app.ranking import components, rank
from app.recommend import display, filters, recommend, score_label


def wine(slug="a", **fields):
    row = dict(slug=slug, winery=slug, grape_varieties=[], food_pairings=[],
               description=None, taste_profile=None, similarity=None,
               user_rating=None, guide_rating=None)
    return {**row, **fields}


def profile(**levels):
    return {"features": {k: {"score": v, "evidence": "цитата"} for k, v in levels.items()}}


def database(rows):
    engine = MagicMock()
    execute = engine.connect.return_value.__enter__.return_value.exec_driver_sql
    execute.return_value.mappings.return_value.all.return_value = rows
    return engine, execute


class FilteringTests(unittest.TestCase):
    @patch("app.llm.ask")
    def test_tannin_direction_in_complex_request(self, ask):
        ask.return_value = Query(tannin_min=4, color="красное", sweetness="сухое", max_price=1500)
        query = parse_query("Красное сухое до 1500 рублей, побольше терпкости")
        self.assertEqual((query.color, query.sweetness, query.max_price), ("красное", "сухое", 1500))
        self.assertEqual((query.tannin_min, query.tannin_max), (4, None))
        ask.return_value = Query()
        self.assertIsNone(parse_query("К стейку до 1500 рублей").tannin_min)
        with self.assertRaises(ValueError):
            Query(tannin_min=4, tannin_max=2)

    @patch("app.llm.ask")
    def test_only_in_stock_does_not_require_food(self, ask):
        ask.return_value = Query(food="Мясо и стейки", color="красное", sweetness="сухое",
                                 max_price=1500, in_stock=True, food_required=False)
        q = parse_query("Красное сухое до 1500 рублей к стейку, только в наличии")
        self.assertIs(q.food_required, False)
        self.assertEqual(q.food, "Мясо и стейки")
        self.assertEqual(filters(q)[1], {"color": "красное", "sweetness": "сухое",
                                        "max_price": Decimal("1500"), "in_stock": True})
        with patch("sys.stdout", new_callable=io.StringIO) as stdout:
            display(q, {"notes": [], "count": 0, "relax": {}})
        params = json.loads(stdout.getvalue().splitlines()[0].split(" ", 1)[1])
        self.assertIs(params["food_required"], False)
        self.assertIs(params["in_stock"], True)

    @patch("app.llm.ask")
    def test_model_controls_pairing_without_word_matching(self, ask):
        for required in (True, False):
            ask.return_value = Query(food="Мясо и стейки", food_required=required)
            result = parse_query("Для меня важна гармония с рибаем")
            self.assertEqual("food" in filters(result)[0], required)
        self.assertEqual(ask.call_count, 2)

    @patch("app.llm.ask")
    def test_model_supplies_normalized_limits(self, ask):
        ask.return_value = Query(min_price=900, max_price=1500.5, in_stock=True)
        q = parse_query("Примерно от девяти сотен до полутора тысяч с полтинником, в продаже")
        self.assertEqual((q.min_price, q.max_price, q.in_stock), (900, 1500.5, True))

    def test_invalid_budget(self):
        with self.assertRaises(ValueError):
            Query(min_price=1500, max_price=1100)

    @patch("app.recommend.embed", return_value=[[0.2] * 1024, [0.7] * 1024])
    def test_open_vocabulary_and_negative_vector(self, embed):
        engine, execute = database([])
        recommend(engine, Query(semantic_query="мокрый сланец", avoid_query="смола"))
        pos, neg = embed.call_args.args[0]
        self.assertIn("мокрый сланец", pos)
        self.assertIn("смола", neg)
        sql, params = execute.call_args.args
        self.assertIn("1 - (w.embedding <=> CAST(%(vector)s", sql)
        self.assertIn("+ (w.embedding <=> CAST(%(avoid)s", sql)
        self.assertEqual(json.loads(params["avoid"])[0], .7)

    def test_validation(self):
        for args in (dict(acidity=6), dict(body=0), dict(food_required=True),
                     dict(max_price=float("nan")), dict(color="белое", exclude_colors=["белое"])):
            with self.subTest(args=args), self.assertRaises(ValueError):
                Query(**args)

    def test_filter_types_and_normalization(self):
        q = Query(min_price=0, max_price=1490.5, in_stock=False, grapes=["ПИНО НУАР"],
                  exclude_grapes=["Шираз"], exclude_regions=["Крыма"], exclude_colors=["Красное"])
        where, values = filters(q)
        self.assertIn("w.active", where.values())
        self.assertEqual(values["min_price"], 0)
        self.assertEqual(values["max_price"], Decimal("1490.5"))
        self.assertIs(values["in_stock"], False)
        self.assertEqual(values["exclude_regions"], ["Крым"])
        self.assertEqual(values["exclude_grapes"], ["Сира"])
        self.assertEqual(values["grapes"], ["Пино Нуар"])
        self.assertEqual(values["exclude_colors"], ["красное"])

    def test_bound_parameters(self):
        region = "Крым' OR TRUE --"
        where, args = filters(Query(region=region))
        self.assertNotIn(region, " ".join(where.values()))
        self.assertEqual(args["region"], region)

    def test_food_preference_and_requirement(self):
        q = Query(food="сыры")
        self.assertNotIn("food", filters(q)[0])
        q.food_required = True
        self.assertEqual(filters(q)[1]["food"], "Сыры")

    def test_relaxation_keeps_budget_stock_exclusions(self):
        engine, execute = database([])
        execute.return_value.scalar_one.return_value = 4
        q = Query(color="белое", region="Кубань", max_price=1300, in_stock=True,
                  exclude_grapes=["Сира"])
        result = recommend(engine, q)
        self.assertEqual(result["wines"], [])
        self.assertEqual(result["relax"], {"region": 4, "color": 4})
        for call in execute.call_args_list[1:]:
            sql, params = call.args
            self.assertIn("o.price <=", sql)
            self.assertIn("o.in_stock =", sql)
            self.assertEqual(params["max_price"], 1300)
            self.assertIn("exclude_grapes", params)
            self.assertEqual(len({"color", "region"} & params.keys()), 1)

    @patch("app.recommend.embed", return_value=[[0.1] * 1024])
    def test_semantics_applied_to_all_filtered_candidates(self, embed):
        engine, execute = database([wine("a", similarity=0.1), wine("b", similarity=0.9)])
        result = recommend(engine, Query(color="розовое", semantic_query="малина"), 1)
        self.assertEqual(result["wines"][0]["slug"], "b")
        sql, params = execute.call_args.args
        self.assertNotIn("LIMIT", sql)
        self.assertIn("LEFT JOIN", sql)
        self.assertIn("<=>", sql)
        self.assertEqual(params["color"], "розовое")
        self.assertEqual(len(json.loads(params["vector"])), 1024)
        embed.assert_called_once()

    @patch("app.recommend.embed", side_effect=RuntimeError("Ollama"))
    def test_offline_fallback(self, embed):
        engine, execute = database([wine(user_rating=5)])
        result = recommend(engine, Query(semantic_query="ягоды", max_price=900))
        self.assertIn("Ollama", result["notes"][0])
        self.assertNotIn("S", result["wines"][0]["parts"])
        self.assertIn("o.price <=", execute.call_args.args[0])


class RankingTests(unittest.TestCase):
    def test_tannin_min_prefers_evidence_and_reports_coverage(self):
        rows = [wine("a", taste_profile=profile(tannin_intensity=3)),
                wine("b"), wine("c", taste_profile=profile(tannin_intensity=4))]
        engine, _ = database(rows)
        result = recommend(engine, Query(tannin_min=4))
        self.assertEqual(result["count"], 3)
        self.assertEqual([r["slug"] for r in result["wines"]], ["c", "b", "a"])
        self.assertIn("Терпкость 4/5", result["wines"][0]["reasons"][0])
        self.assertIn("нет оценки терпкости", result["wines"][1]["reasons"][0])
        self.assertIn("Оценка есть у 2 из 3", result["notes"][0])
        self.assertIn("по терпкости — 1", result["notes"][0])

    def test_final_scores_follow_selection_order(self):
        rows = [wine("a", similarity=.8084, grape_varieties=["Каберне Совиньон"]),
                wine("b", similarity=.7949, grape_varieties=["Марселан"]),
                wine("c", similarity=.8032, grape_varieties=["Каберне Совиньон", "Мерло"])]
        results = rank(rows, Query())
        self.assertEqual([r["slug"] for r in results], ["a", "b", "c"])
        self.assertEqual([score_label(w) for w in results],
                         ["Итог 80.84/100", "Итог 79.49/100", "Итог 79.32/100 (80.32 − 1 за повтор)"])
        self.assertEqual(score_label(rank([wine()], Query())[0]), "нет данных для оценки")

    def test_weights_and_renormalization(self):
        row = wine(food_pairings=["Сыры"], similarity=0.6, user_rating=4, guide_rating=5)
        score = rank([row], Query(food="Сыры", semantic_query="ягоды"))[0]["score"]
        self.assertEqual(score, round(100 * (30 + 20 * .6 + 5 * .9) / 55, 2))

    def test_missing_taste_is_unknown(self):
        query = Query(tannin_max=2)
        rows = [wine("a", taste_profile=profile(tannin_intensity=4)), wine("b"),
                wine("c", taste_profile=profile(tannin_intensity=2))]
        results = rank(rows, query)
        self.assertEqual([r["slug"] for r in results], ["c", "b", "a"])
        self.assertNotIn("T", results[1]["parts"])
        self.assertEqual(results[1]["missing"], ["T"])

    def test_evidence_and_context(self):
        q = Query(acidity=3, body=4, occasion="пикник")
        row = wine(taste_profile=profile(acidity=3, body=2), description="Для пикника")
        parts, reasons = components(row, q)
        self.assertEqual(parts, {"T": .75, "C": 1})
        self.assertIn("цитата", reasons[0])
        self.assertNotIn("P", parts)

    def test_diversity_and_stability(self):
        rows = [wine("b", winery="X", user_rating=5), wine("c", user_rating=4.95),
                wine("a", winery="X", user_rating=5)]
        for pool in (rows, reversed(rows)):
            results = rank(pool, Query())
            self.assertEqual([r["slug"] for r in results], ["a", "c", "b"])
            self.assertEqual(results[0]["penalty"], 0)
            self.assertEqual(results[2]["penalty"], 3)

    def test_no_rating_or_signal(self):
        self.assertIsNone(rank([wine()], Query())[0]["score"])
        self.assertEqual(rank([], Query()), [])
        with self.assertRaises(ValueError):
            rank([], Query(), limit=0)

    def test_absent_rating_does_not_beat_semantic_match(self):
        rows = [wine("a", similarity=0.9), wine("b", similarity=0.3, user_rating=5)]
        results = rank(rows, Query(semantic_query="цветочное"))
        self.assertEqual(results[0]["slug"], "a")
        self.assertEqual(results[0]["missing"], ["R"])


if __name__ == "__main__":
    unittest.main()
