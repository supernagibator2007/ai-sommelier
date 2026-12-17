import json
import unittest
from unittest.mock import patch
from pydantic import ValidationError

from app.llm import Query, Taste, extract, parse_query
from pipeline.enrich import run


class ModelTests(unittest.TestCase):
    def test_bad_filter(self):
        for args in [dict(min_price=5,max_price=1), dict(food="несуществующее блюдо"),
                     dict(region="Крым",exclude_regions=["Крым"]),dict(unexpected=True)]:
            with self.assertRaises(ValidationError):
                Query(**args)

    @patch("app.llm.requests.post")
    def test_chat(self, post):
        post.return_value.json.side_effect = [
            {"message":{"content":"oops"}},
            {"message":{"content":'{"food":"Сыры","max_price":900}'}}]
        self.assertEqual(parse_query("К сыру до 900").food,"Сыры")
        self.assertEqual(post.call_count,2)
        payload = post.call_args.kwargs["json"]
        self.assertFalse(payload["stream"])
        self.assertIn("properties", payload["format"])

    @patch("app.llm.ask")
    def test_evidence(self, ask):
        ask.return_value = Taste(acidity={"score":4, "evidence":"высокая кислотность"},
                                 body={"score":4, "evidence":"полное тело"},
                                 aroma_tags=["вишня","малина"])
        result = extract("Вишня. Высокая кислотность.")
        self.assertEqual(result["acidity"]["score"],4)
        self.assertEqual(result["aroma_tags"],["вишня"])
        self.assertNotIn("body",result)

    @patch("builtins.print")
    @patch("pipeline.enrich.engine")
    @patch("pipeline.enrich.extract",return_value={})
    def test_preview_and_write(self, extract_mock, engine, output):
        conn = engine.connect.return_value.__enter__.return_value
        conn.execute.return_value.all.return_value = [("a","текст")]
        run(preview=True, llm=True)
        engine.begin.assert_not_called()
        run(llm=True)
        engine.begin.assert_called_once()

    @patch("app.llm.requests.post")
    def test_food_categories(self, post):
        for phrase, raw, expected in [
            ("Красное сухое до 1500 рублей к стейку", "мясо и стейки", "Мясо и стейки"),
            ("Хочу вино к курице", " блюда  из птицы ", "Блюда из птицы"),
        ]:
            parsed = {"food": raw, "max_price": 1500 if expected == "Мясо и стейки" else None}
            post.return_value.json.return_value = {"message": {"content": json.dumps(parsed)}}
            query = parse_query(phrase)
            self.assertEqual(query.food, expected)
            self.assertEqual(query.max_price, 1500 if "стейку" in phrase else None)
            choice = post.call_args.kwargs["json"]["format"]["properties"]["food"]
            self.assertIn(expected, choice["anyOf"][0]["enum"])
        self.assertEqual(post.call_count, 2)

    @patch("app.llm.ask")
    def test_gift(self, ask):
        ask.return_value = Query(recipient="gift", max_price=2000, sweetness="полусухое")
        query = parse_query("В подарок папе до 2000, он любит полусухое")
        self.assertEqual((query.recipient, query.max_price, query.sweetness, query.color),
                         ("gift", 2000, "полусухое", None))
        ask.return_value = Query()
        query = parse_query("Не полусухое, урожай до 2000 года")
        self.assertIsNone(query.sweetness)
        self.assertIsNone(query.max_price)

    @patch("app.llm.ask")
    def test_explicit_levels(self, ask):
        ask.return_value = Taste(acidity={"score": 5, "evidence": "Высокая кислотность"},
                                 body={"score": 5, "evidence": "Лёгкое тело"})
        result = extract("Высокая кислотность. Мягкие танины. Лёгкое тело.")
        self.assertEqual(result["acidity"]["score"], 4)
        self.assertEqual(result["body"], {"score": 2, "evidence": "Лёгкое тело"})
        self.assertNotIn("tannin_intensity", result)
        ask.return_value = Taste()
        self.assertEqual(extract("Очень высокая кислотность.")["acidity"]["score"], 5)
        self.assertNotIn("acidity", extract("Не очень высокая кислотность."))


class FastTasteTests(unittest.TestCase):
    def test_features(self):
        from app.taste import extract_fast
        text = ("В аромате вишня и малина. Вкус с яркой кислотностью, мягкими танинами "
                "и долгим послевкусием с оттенками шоколада.")
        result = extract_fast(text)
        self.assertEqual(result["aroma_tags"], ["вишня", "малина"])
        self.assertEqual(result["aftertaste_tags"], ["шоколада"])
        self.assertEqual(result["acidity"], {"score": 4, "evidence": "яркой кислотностью"})
        self.assertEqual(result["aftertaste_length"]["score"], 4)
        self.assertEqual(result["tannin_texture"], "мягкими танинами")
        self.assertNotIn("tannin_intensity", result)

    def test_missing_and_conflicting(self):
        from app.taste import extract_fast
        self.assertEqual(extract_fast("Не очень высокая кислотность. Нет сведений о выдержке."), {})
        self.assertNotIn("acidity", extract_fast("Низкая кислотность. Высокая кислотность."))
        self.assertEqual(extract_fast("Лёгкое тело.")["body"]["score"], 2)

    @patch("builtins.print")
    @patch("pipeline.enrich.engine")
    @patch("pipeline.enrich.extract")
    def test_fast_batch(self, llm, engine, output):
        import json
        conn = engine.connect.return_value.__enter__.return_value
        conn.execute.return_value.all.return_value = [("a","Лёгкое тело."), ("b","Вкус: вишня.")]
        writer = engine.begin.return_value.__enter__.return_value
        writer.execute.return_value.rowcount = 2
        run()
        llm.assert_not_called()
        writer.execute.assert_called_once()
        data = json.loads(writer.execute.call_args.args[1]["rows"])
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]["profile"]["method"], "rules")
        self.assertEqual(data[1]["profile"]["features"]["taste_tags"], ["вишня"])

    @patch("builtins.print")
    @patch("pipeline.enrich.engine")
    def test_preview_includes_processed(self, engine, output):
        conn = engine.connect.return_value.__enter__.return_value
        conn.execute.return_value.all.return_value = [("a", "Мягкие танины.")]
        run(limit=3, preview=True)
        self.assertEqual(conn.execute.call_args.args[1], {"refresh": True, "limit": 3})
        engine.begin.assert_not_called()

    @patch("builtins.print")
    @patch("pipeline.enrich.engine")
    def test_empty_queue(self, engine, output):
        conn = engine.connect.return_value.__enter__.return_value
        conn.execute.return_value.all.return_value = []
        for counts, message in [
            ((2253, 2252, 2252, 2179), "2252/2252 · с признаками: 2179"),
            ((2253, 0, 0, 0), "нет непустых описаний"),
            ((0, 0, 0, 0), "Нет активных вин"),
        ]:
            output.reset_mock()
            conn.execute.return_value.one.return_value = counts
            run()
            self.assertIn(message, str(output.call_args_list))
            engine.begin.assert_not_called()
