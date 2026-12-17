import json
import unittest
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.agent import chat, history
from app.dialogue import merge, turn
from app.llm import Decision, Query
from app.recommend import recommend


def card(i):
    return dict(slug=f"wine-{i}", name=f"Вино {i}", winery="Винодельня", region="Кубань",
                color="красное", sweetness="сухое", grape_varieties=["Сира"],
                source_url=f"https://vino-svoe.ru/wines/wine-{i}", in_stock=True,
                price=str(1000+i*100), source="offers_test.csv", score=95,
                parts={"F": 1.0, "R": 0.9}, reasons=["Подходит к стейку"], penalty=0)


class DialogueTests(unittest.TestCase):
    def setUp(self):
        self.uid = str(uuid4())
        self.conn = MagicMock()
        self.state = {"filters": {"max_price": 1500, "color": "красное", "in_stock": True},
                      "cards": [card(i) for i in range(1, 4)], "seen": [f"wine-{i}" for i in range(1, 4)]}
        self.pick = self.enterContext(patch("app.dialogue.recommend"))
        self.pick.return_value = {"count": 1, "wines": [dict(card(4), price=Decimal("1400.00"))],
                                  "relax": {}, "notes": []}
        self.save = self.enterContext(patch("app.dialogue.record"))
        self.parse = self.enterContext(patch("app.llm.ask"))
        self.profile = self.enterContext(patch("app.dialogue.load_profile", return_value={}))

    def step(self, text, action="update", *, refs=(), clear=(), limit=None, **changes):
        self.parse.return_value = Decision(action=action, refs=list(refs), clear=list(clear),
                                           limit=limit, changes=changes)
        calls = self.parse.call_count
        self.state, reply, wines = turn(None, self.conn, self.uid, self.state, text)
        self.assertEqual(self.parse.call_count - calls, int(text not in ("/reset", "/help")))
        if self.parse.call_count > calls:
            self.assertEqual(json.loads(self.parse.call_args.args[1])["message"], text)
        json.dumps(self.state, allow_nan=False)
        return reply, wines

    def test_followup(self):
        self.step("А теперь белое", color="белое")
        self.assertEqual(self.state["filters"], {"color": "белое", "in_stock": True, "max_price": 1500})
        self.assertEqual(self.state["cards"][0]["price"], "1400.00")

    def test_change_requirement_without_changing_food(self):
        reply, _ = self.step("Строго к стейку, только в наличии", food="Мясо и стейки", food_required=True, in_stock=True)
        self.assertIn("обязательное условие", reply)
        self.step("До 1200", max_price=1200)
        self.assertTrue(self.pick.call_args.args[1].food_required)
        reply, _ = self.step("Желательно к стейку", food="Мясо и стейки", food_required=False)
        query = self.pick.call_args.args[1]
        self.assertIn("пожелание", reply)
        self.assertFalse(query.food_required)
        self.assertEqual((query.food, query.max_price, query.in_stock), ("Мясо и стейки", 1200, True))

    def test_penalty_in_cards_and_explanations(self):
        self.pick.return_value["wines"][0].update(score=80.32, penalty=1)
        for reply, _ in [self.step("До 1450", max_price=1450),
                         self.step("Почему первое?", "explain", refs=[1])]:
            self.assertIn("Итог 79.32/100 (80.32 − 1 за повтор)", reply)
            self.assertEqual(reply.count("за повтор"), 1)

    def test_gift_context_and_negations(self):
        q = merge({"region": "Крым", "recipient": "gift", "max_price": 1200},
                  Query(exclude_regions=["Крым"]))
        self.assertIsNone(q.region)
        self.assertEqual((q.recipient, q.max_price, q.exclude_regions), ("gift", 1200, ["Крым"]))

    def test_grape_replacement(self):
        q = merge({"grapes": ["Мерло", "Сира"]}, Query(exclude_grapes=["Шираз"]))
        self.assertEqual(q.grapes, ["Мерло"])
        self.assertEqual(q.exclude_grapes, ["Шираз"])

    def test_explicit_budget_removal(self):
        self.step("Убери бюджет", clear=["min_price", "max_price"])
        self.assertNotIn("max_price", self.state["filters"])
        self.assertTrue(self.state["filters"]["in_stock"])

    def test_clarify_and_choose(self):
        self.state = {}
        self.assertIn("Какое", self.step("Подбери вино")[0])
        self.assertFalse(self.step("до 1 500", max_price=1500)[1])
        self.assertTrue(self.step("подбери вино")[1])
        self.pick.assert_called_once()
        self.step("сброс", "reset")
        self.assertEqual(self.state, {})
        self.assertTrue(self.step("Выбери сам", "choose")[1])

    def test_profile_skips_question(self):
        self.profile.return_value = {"color": {"красное": 1}}
        self.state = {}
        self.assertTrue(self.step("хочу вино")[1])

    def test_followup_reaction(self):
        self.assertIn("номер", self.step("Не понравилось, слишком терпкое", "dislike", tannin_max=2)[0])
        self.save.assert_not_called()
        self.step("Второе", "resolve", refs=[2])
        self.assertEqual(self.save.call_args.args[2:4], ("dislike", "wine-2"))
        self.assertIn("слишком терпкое", self.save.call_args.kwargs["reason"])

    def test_no_accidental_feedback(self):
        self.step("Не добавляй второе в избранное", "cancel")
        self.step("Хочу белое, не слишком терпкое", color="белое", tannin_max=2)
        self.save.assert_not_called()
        self.pick.assert_called_once()

    def test_index_outside_results(self):
        self.step("Понравилось пятое", "like", refs=[5])
        self.save.assert_not_called()
        self.step("1", "resolve", refs=[1])
        self.assertEqual(self.save.call_args.args[2:4], ("like", "wine-1"))

    def test_gift_feedback(self):
        self.state["filters"]["recipient"] = "gift"
        self.step("Третье не понравилось", "dislike", refs=[3])
        self.assertEqual(self.save.call_args.kwargs["recipient"], "gift")
        self.step("Добавь второе в избранное", "favorite", refs=[2])
        self.step("Запомни, что я люблю красное", "preference", color="красное")
        self.save.assert_called_once()

    def test_preference_and_favorites(self):
        self.step("Запомни, я люблю красное", "preference", color="красное")
        self.assertEqual(self.save.call_args.args[2], "preference")
        self.step("Добавь первое в избранное", "favorite", refs=[1])
        self.assertEqual(self.save.call_args.args[2:4], ("favorite", "wine-1"))
        self.step("Убери второе из избранного", "unfavorite", refs=[2])
        self.assertEqual(self.save.call_args.args[2:4], ("unfavorite", "wine-2"))

    def test_price(self):
        self.step("А теперь подешевле", "cheaper")
        self.assertEqual(self.state["filters"]["max_price"], 1099.99)

    def test_more_and_similar(self):
        self.step("Похожее на второе", "similar", refs=[2])
        self.assertEqual(self.pick.call_args.kwargs["similar_to"], "wine-2")
        self.step("Покажи ещё", "more")
        self.assertEqual(self.pick.call_args.kwargs["exclude"], ["wine-1", "wine-2", "wine-3", "wine-4"])
        self.assertEqual(self.pick.call_args.kwargs["similar_to"], "wine-2")

    def test_exhaustion_preserves_numbers(self):
        self.pick.return_value = dict(count=0, wines=[], notes=[], relax={})
        self.step("ещё", "more")
        self.assertEqual(self.state["cards"][0]["slug"], "wine-1")

    def test_size_is_per_response(self):
        self.state = {}
        self.step("Дай пять красных до 1500", color="красное", max_price=1500, limit=5)
        self.assertEqual(self.pick.call_args.kwargs["limit"], 5)
        self.assertEqual(self.state["filters"], {"color": "красное", "max_price": 1500})
        self.step("Ещё", "more")
        self.assertEqual(self.pick.call_args.kwargs["limit"], 3)
        self.step("Теперь семь белых", color="белое", limit=7)
        self.assertEqual(self.pick.call_args.kwargs["limit"], 7)
        self.assertEqual(self.state["filters"], {"color": "белое", "max_price": 1500})

    def test_count_survives_clarification_only(self):
        self.state = {}
        self.step("Подбери пять вин", limit=5)
        self.pick.assert_not_called()
        self.step("Сухие красные", color="красное", sweetness="сухое")
        self.assertEqual(self.pick.call_args.kwargs["limit"], 5)
        self.assertNotIn("pending_limit", self.state)
        self.step("Подбери восемь похожих", "similar", limit=8, refs=[99])
        self.step("Первое", "resolve", refs=[1])
        self.assertEqual(self.pick.call_args.kwargs["limit"], 8)

    def test_zero_and_non_integer_limits_are_invalid(self):
        for value in (0, -1, 1.5, True, "10"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                Decision(action="more", limit=value)

    def test_comparison_and_why(self):
        text = self.step("Сравни первое и третье", "compare", refs=[1, 3])[0]
        self.assertIn("на 200 ₽", text)
        self.assertNotIn("Вино 2", text)
        self.assertIn("Подходит к стейку", self.step("Почему второе?", "explain", refs=[2])[0])
        self.pick.assert_not_called()

    def test_short_why_keeps_original_cards_and_filters(self):
        before = json.dumps(self.state)
        expected, _ = self.step("Почему первое?", "explain", refs=[1])
        for phrase in ("поч 1", "поч 1", "почему 1", "Поч. №1?", "пчм первое"):
            self.assertEqual(self.step(phrase, "explain", refs=[1]), (expected, []))
            self.assertEqual(json.dumps(self.state), before)
        self.assertIn("номер", self.step("поч", "explain")[0])
        self.assertEqual(self.step("1", "resolve", refs=[1]), (expected, []))
        self.pick.assert_not_called()
        self.save.assert_not_called()

    def test_tannin_edits_preserve_other_constraints(self):
        base = dict(self.state["filters"], sweetness="сухое", food="Мясо и стейки")
        self.state["filters"] = dict(base, tannin_max=2)
        for phrase, change in (
            ("а если добавить терпкости", {"tannin_min": 4}),
            ("Поменьше танинов", {"tannin_max": 2}),
            ("Потерпче", {"tannin_min": 4}),
            ("Убери терпкость", {}),
        ):
            self.step(phrase, clear=[] if change else ["tannin_min", "tannin_max"], **change)
            self.assertEqual(self.state["filters"], {**base, **change})
        self.save.assert_not_called()

    def test_tannin_request_without_other_filters(self):
        self.state = {}
        self.step("Давай больше терпкости", tannin_min=4)
        self.assertEqual(self.pick.call_args.args[1].tannin_min, 4)

    def test_relax(self):
        self.pick.return_value = dict(count=0, wines=[], notes=[], relax={"region": 4})
        self.assertIn("вариантов: 4", self.step("из Самары", region="Самара")[0])
        self.assertEqual(self.state["filters"]["region"], "Самара")
        self.step("Убери регион", clear=["region"])
        self.assertEqual(self.state["filters"], {"color": "красное", "max_price": 1500, "in_stock": True})

    def test_off_topic(self):
        self.assertIn("выбором вина", self.step("Погода в Москве?", "out_of_scope")[0])
        self.pick.assert_not_called()


    def test_unseen_descriptors_accumulate_and_can_be_replaced(self):
        self.step("Будто дождь в сосновом бору", semantic_query="мокрая хвоя")
        self.step("Ещё хочется чего-то кондитерского, дым мешает",
                  semantic_query="сливочная выпечка", avoid_query="дым")
        self.assertEqual(self.state["filters"]["semantic_query"], "мокрая хвоя, сливочная выпечка")
        self.assertEqual(self.state["filters"]["avoid_query"], "дым")
        self.step("Поменяем лес на море", clear=["semantic_query"],
                  semantic_query="морская соль, сливочная выпечка")
        self.assertEqual(self.state["filters"]["semantic_query"], "морская соль, сливочная выпечка")
        self.assertEqual(self.state["filters"]["max_price"], 1500)
        self.assertEqual(self.state["filters"]["avoid_query"], "дым")
        self.save.assert_not_called()

    def test_context_and_empty_updates(self):
        original = dict(self.state)
        self.step("Эм?..")
        payload = json.loads(self.parse.call_args.args[1])
        self.assertEqual(payload["filters"], original["filters"])
        self.assertEqual(payload["cards"][0]["number"], 1)
        self.assertEqual(payload["cards"][0]["name"], "Вино 1")
        self.assertEqual(self.state, original)
        self.pick.assert_not_called()
        self.save.assert_not_called()

    def test_local_commands_only(self):
        self.step("/help")
        self.step("/reset")
        self.assertEqual(self.state, {})
        self.parse.assert_not_called()

    def test_invalid_ref_and_clear(self):
        self.assertIn("номер", self.step("Что за вино?", "like", refs=[0])[0])
        self.save.assert_not_called()
        with self.assertRaises(ValueError):
            Decision(action="update", clear=["user_id"])

    def test_intent_is_not_guessed_from_words(self):
        self.step("Почему первое?", "clarify")
        self.pick.assert_not_called()
        self.step("Красное", "explain", refs=[2])
        self.pick.assert_not_called()
        self.step("Выбери сам", "update", body=2, acidity=4)
        self.assertEqual(self.state["filters"]["body"], 2)

    def test_model_failure_leaves_state_intact(self):
        old = json.dumps(self.state)
        self.parse.side_effect = RuntimeError("offline")
        with self.assertRaises(RuntimeError):
            self.step("Добавь первое в избранное")
        self.assertEqual(json.dumps(self.state), old)
        self.save.assert_not_called()
        self.pick.assert_not_called()


class PaginationTests(unittest.TestCase):
    @patch("app.llm.requests.post")
    def test_numbered_turns_with_ranking(self, post):
        """От HTTP-ответа Ollama до выдачи. SQL возвращает оставшиеся строки."""
        conn = MagicMock()
        rows = [dict(card(i), food_pairings=["Мясо и стейки"], taste_profile=None,
                     similarity=None, user_rating=4, guide_rating=None, description=None,
                     price=Decimal("1190")) for i in range(4, 16)]
        state = {"filters": {"food": "Мясо и стейки", "color": "красное", "sweetness": "сухое",
                             "max_price": 1500, "in_stock": True},
                 "cards": [card(i) for i in range(1, 4)], "seen": ["wine-1", "wine-2", "wine-3"]}
        original = json.dumps(state)

        def send(message, action, refs, limit=None):
            nonlocal state
            plan = {"action": action, "refs": refs, "limit": limit}
            post.return_value.json.return_value = {"message": {"content": json.dumps(plan)}}
            state, answer, cards = turn(None, conn, None, state, message)
            return answer, cards

        text, _ = send("поч 1", "explain", [1])
        self.assertIn("Вино 1", text)
        self.assertEqual(json.dumps(state), original)
        conn.exec_driver_sql.assert_not_called()
        select = conn.exec_driver_sql.return_value.mappings.return_value
        select.all.return_value = rows
        with patch("app.recommend.embed", return_value=[[0.5] * 1024]):
            text, ten = send("покажи еще 10 штук", "more", [], 10)
            self.assertEqual(len(ten), 10)
            self.assertIn("Показываю 10.", text)
            self.assertIn("10. " + ten[-1]["name"] + " ·", text)
            self.assertEqual(state["filters"], json.loads(original)["filters"])
            self.assertEqual(conn.exec_driver_sql.call_args.args[1]["skip"], json.loads(original)["seen"])
            before = json.dumps(state)
            text, _ = send("Почему 10?", "explain", [10])
            self.assertIn(ten[-1]["source_url"], text)
            self.assertEqual(json.dumps(state), before)
            self.assertEqual(conn.exec_driver_sql.call_count, 1)
            select.all.return_value = [w for w in rows if w["slug"] not in state["seen"]]
            text, rest = send("Ещё 10", "more", [])
            self.assertEqual(len(rest), 2)
            self.assertIn("Показываю 2.", text)
            self.assertEqual(len(conn.exec_driver_sql.call_args.args[1]["skip"]), 13)
            self.assertEqual(len(set(state["seen"])), 15)
            select.all.return_value = []
            conn.exec_driver_sql.return_value.scalar_one.return_value = 0
            text, empty = send("Ещё 10", "more", [], 10)
            self.assertFalse(empty)
            self.assertEqual(state["cards"], rest)


class StorageTests(unittest.TestCase):
    def test_unknown_owner(self):
        engine = MagicMock()
        for block in (engine.begin, engine.connect):
            execute = block.return_value.__enter__.return_value.exec_driver_sql
            execute.return_value.scalar_one_or_none.return_value = None
        with self.assertRaises(ValueError):
            history(engine, uuid4(), uuid4())
        with self.assertRaises(ValueError):
            chat(engine, uuid4(), uuid4(), "покажи ещё")
        write = engine.begin.return_value.__enter__.return_value.exec_driver_sql
        write.assert_called_once()
        self.assertIn("user_id", write.call_args.args[0])

    @patch("app.llm.ask", return_value=Decision(action="help"))
    def test_atomic_save(self, ask):
        engine = MagicMock()
        execute = engine.begin.return_value.__enter__.return_value.exec_driver_sql
        execute.return_value.scalar_one_or_none.return_value = {}
        chat(engine, uuid4(), uuid4(), "Привет")
        self.assertEqual(execute.call_count, 3)
        self.assertIn("FOR UPDATE", execute.call_args_list[0].args[0])
        self.assertIn("UPDATE conversations", execute.call_args_list[1].args[0])
        sql, params = execute.call_args.args
        self.assertIn("INSERT INTO messages", sql)
        self.assertEqual(params["question"], "Привет")
        self.assertEqual(json.loads(params["cards"]), [])

    @patch("app.recommend.embed")
    def test_similar_uses_database_vector(self, embed):
        engine = MagicMock()
        execute = engine.connect.return_value.__enter__.return_value.exec_driver_sql
        execute.return_value.scalar_one_or_none.return_value = "[0.5,0.5]"
        execute.return_value.mappings.return_value.all.return_value = []
        recommend(engine, Query(max_price=1200, semantic_query="ягоды"),
                  similar_to="wine-2", exclude=["wine-1"])
        sql, params = execute.call_args.args
        self.assertEqual(params["skip"], ["wine-1", "wine-2"])
        self.assertEqual(params["vector"], "[0.5,0.5]")
        self.assertIn("o.price <=", sql)
        self.assertIn("<=>", sql)
        embed.assert_not_called()


if __name__ == "__main__":
    unittest.main()
