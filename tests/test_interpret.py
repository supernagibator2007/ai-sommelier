"""Проверки формата Ollama и отдельный прогон с локальной моделью по запросу."""
import json
import os
import unittest
from unittest.mock import patch

from app.llm import interpret, parse_query


def context():
    return {
        "filters": {"max_price": 1500, "color": "красное", "food": "Мясо и стейки"},
        "cards": [{"name": "Альфа", "price": "1100"}, {"name": "Бета", "price": "1300"}],
    }


class ModelContract(unittest.TestCase):
    @patch("app.llm.requests.post")
    def test_structured_turn_and_context(self, post):
        decision = {"action": "update", "changes": {"semantic_query": "аромат осеннего леса",
                                                   "avoid_query": "ментол"}, "clear": ["food"]}
        post.return_value.json.return_value = {"message": {"content": json.dumps(decision)}}
        msg = "Хочу ощущение леса в октябре, без мятного холода, еда уже не важна"
        plan = interpret(msg, context())
        self.assertEqual(plan.changes.avoid_query, "ментол")
        self.assertEqual(plan.clear, ["food"])
        body = post.call_args.kwargs["json"]
        schema = body["format"]
        self.assertIn("action", schema["required"])
        self.assertIn("limit", schema["required"])
        self.assertIn("Мясо и стейки", schema["$defs"]["Query"]["properties"]["food"]["anyOf"][0]["enum"])
        request = json.loads(body["messages"][1]["content"])
        self.assertEqual(request["message"], msg)
        self.assertEqual(request["cards"][1]["name"], "Бета")
        self.assertEqual(request["filters"]["max_price"], 1500)

    @patch("app.llm.requests.post")
    def test_numbered_question_cannot_set_food(self, post):
        post.return_value.json.side_effect = [
            {"message": {"content": '{"action":"update","changes":{"food":"Закуски"}}'}},
            {"message": {"content": '{"action":"explain","refs":[1],"limit":null}'}},
        ]
        decision = interpret("поч 1", context())
        self.assertEqual((decision.action, decision.refs, decision.limit), ("explain", [1], None))
        self.assertEqual(post.call_count, 2)
        body = post.call_args.kwargs["json"]
        self.assertEqual(set(body["format"]["properties"]), {"action", "refs", "limit"})
        self.assertNotIn("Закуски", body["messages"][0]["content"])

    @patch("app.llm.requests.post")
    def test_pagination_quantity_and_card_position(self, post):
        for text, raw, expected in (
            ("Покажи еще 10 штук", ("more", [], 10), ("more", [], 10)),
            ("Можно следующие 8?", ("more", [8], None), ("more", [], 8)),
            ("Покажи ещё 0", ("more", [], None), ("clarify", [], None)),
            ("Сравни 1 и 2", ("compare", [1, 2], None), ("compare", [1, 2], None)),
            ("Дай 4 похожих на 2", ("similar", [2], 4), ("similar", [2], 4)),
        ):
            with self.subTest(text=text):
                data = dict(zip(("action", "refs", "limit"), raw))
                post.return_value.json.return_value = {"message": {"content": json.dumps(data)}}
                plan = interpret(text, context())
                self.assertEqual((plan.action, plan.refs, plan.limit), expected)

    @patch("app.llm.requests.post")
    def test_quantity_and_budget_are_independent(self, post):
        post.return_value.json.side_effect = [
            {"message": {"content": '{"action":"other","refs":[],"limit":null}'}},
            {"message": {"content": '{"action":"update","limit":6,"changes":{"max_price":1100}}'}},
        ]
        plan = interpret("Шесть вариантов до 1100", context())
        self.assertEqual((plan.action, plan.limit, plan.changes.max_price), ("update", 6, 1100))
        self.assertEqual(post.call_count, 2)

    @patch("app.llm.requests.post")
    def test_pending_answer_bypasses_numbered_turn(self, post):
        state = dict(context(), pending={"action": "favorite", "message": "В избранное"})
        post.return_value.json.return_value = {"message": {"content": '{"action":"resolve","refs":[2]}'}}
        self.assertEqual(interpret("2", state).action, "resolve")
        self.assertIn("changes", post.call_args.kwargs["json"]["format"]["properties"])
        self.assertEqual(post.call_count, 1)

    @patch("app.llm.requests.post")
    def test_bad_output_cannot_execute(self, post):
        post.return_value.json.return_value = {"message": {"content": '{"action":"delete","sql":"..."}'}}
        with self.assertRaises(ValueError):
            interpret("удали", context())
        self.assertEqual(post.call_count, 2)


@unittest.skipUnless(os.getenv("WINE_TEST_OLLAMA") == "1", "Требуется запущенная Ollama")
class LiveInterpretation(unittest.TestCase):
    """Только модель и схема, без базы данных. Формулировки отсутствуют в промпте."""
    def test_new_words(self):
        plan = interpret("Мне бы ещё запах разогретого солнцем можжевельника, а копоти поменьше", context())
        self.assertEqual(plan.action, "update", plan)
        self.assertTrue(plan.changes.semantic_query, plan)
        self.assertTrue(plan.changes.avoid_query, plan)

    def test_reference(self):
        for phrase, ref in (("Чем тебя зацепила вторая бутылка?", 2), ("поч 2", 2), ("поч 1", 1)):
            with self.subTest(phrase=phrase):
                plan = interpret(phrase, context())
                self.assertEqual((plan.action, plan.refs), ("explain", [ref]), plan)
                self.assertIsNone(plan.changes.food)

    def test_next_page(self):
        for phrase, n in (("покажи еще 10 штук", 10), ("Можно ещё восемь?", 8)):
            with self.subTest(phrase=phrase):
                plan = interpret(phrase, context())
                self.assertEqual((plan.action, plan.limit, plan.refs), ("more", n, []), plan)

    def test_initial_quantity(self):
        plan = interpret("Подбери 6 белых вин до 1600 рублей", {})
        self.assertEqual((plan.limit, plan.changes.max_price, plan.changes.color), (6, 1600, "белое"), plan)

    def test_strength(self):
        plan = interpret("Хочется поощутимее терпкость, чтоб прямо рот вязало", context())
        self.assertEqual(plan.action, "update", plan)
        self.assertGreaterEqual(plan.changes.tannin_min or 0, 4, plan)

    def test_scope_of_stock(self):
        q = parse_query("Красное сухое до 1500 рублей к стейку, только в наличии")
        self.assertEqual((q.max_price, q.in_stock, q.food, bool(q.food_required)),
                         (1500, True, "Мясо и стейки", False), q)
