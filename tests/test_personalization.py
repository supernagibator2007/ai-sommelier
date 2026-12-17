import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.llm import Query, parse_query
from app.personalization import record
from app.profile import (attributes, build_profile, personal_score, legacy_preference as preference,
                         pack_reason, unpack_reason)
from app.ranking import rank
from app.recommend import recommend


def database(rows):
    engine = MagicMock()
    execute = engine.connect.return_value.__enter__.return_value.exec_driver_sql
    execute.return_value.mappings.return_value.all.return_value = rows
    return engine, execute


def wine(slug="a", **fields):
    row = dict(slug=slug, winery=slug, grape_varieties=[], food_pairings=[], description=None,
               taste_profile=None, similarity=None, user_rating=None, guide_rating=None)
    return {**row, **fields}


def profile(**levels):
    return {"features": {k: {"score": v} for k, v in levels.items()}}


def event(action="like", slug="a", reason=None, recipient="self", **kw):
    return wine(slug, action=action, recipient=recipient, reason=reason, color="красное",
                sweetness="сухое", region="Кубань", **kw)


class ProfileTests(unittest.TestCase):
    def test_signals_and_duplicates(self):
        view = event("view")
        weak = build_profile([view, view], [])
        saved = build_profile([view], [view])
        strong = build_profile([event()], [])
        self.assertEqual(weak, build_profile([view], []))
        self.assertEqual(strong, build_profile([event(), view, event()], [view]))
        self.assertLess(weak["color"]["красное"], saved["color"]["красное"])
        self.assertLess(saved["color"]["красное"], strong["color"]["красное"])
        self.assertEqual(build_profile([], []), {})

    def test_latest_decision(self):
        bad = event("dislike", reason="слишком терпкое")
        self.assertEqual(build_profile([event(), bad], [event()]),
                         {"levels": {"tannin_intensity": -2}, "disliked": ["a"]})
        self.assertEqual(build_profile([bad, event()], []), build_profile([event()], []))
        self.assertEqual(build_profile([event("dislike", reason="не моё")], []), {"disliked": ["a"]})

    def test_other_recipients_do_not_train(self):
        history = [event(), event("dislike", recipient="gift"), event("view", "b", recipient="group"),
                   event("preference", reason="люблю белое", recipient="other")]
        self.assertEqual(build_profile(history, []), build_profile([event()], []))

    def test_explicit_and_targeted(self):
        self.assertEqual(preference("не люблю кислое"), {("levels", "acidity"): -1})
        self.assertEqual(preference("люблю лёгкие вина"), {("levels", "body"): -1})
        self.assertEqual(preference("люблю экстра брют"), {("sweetness", "экстра брют"): 1})
        events = [event("preference", reason="люблю белое сухое"),
                  event("preference", reason="не люблю белое")]
        self.assertEqual(build_profile(events, []), {"color": {"белое": -3}, "sweetness": {"сухое": 3}})

    def test_dynamic_profile_and_original_reason(self):
        changes = Query(semantic_query="меловая пыль", avoid_query="мармелад", acidity=4)
        original = "Хочу ощущение мела, яркую свежесть, без мармеладности"
        encoded = pack_reason(original, attributes(changes))
        self.assertEqual(unpack_reason(encoded)[0], original)
        profile = build_profile([event("preference", reason=encoded)], [])
        self.assertEqual(profile["descriptors"], {"меловая пыль": 3, "мармелад": -3})
        self.assertEqual(profile["levels"], {"acidity": 3})

    @patch("app.recommend.embed", return_value=[[.2] * 1024])
    @patch("app.recommend.load_profile", return_value={"descriptors": {"хвоя": 3}})
    def test_descriptors_only_in_own_search(self, load, embed):
        engine, _ = database([])
        recommend(engine, Query(), user_id=uuid4())
        self.assertIn("хвоя", embed.call_args.args[0][0])
        recommend(engine, Query(recipient="gift"), user_id=uuid4())
        embed.assert_called_once()

    def test_gift_stored_without_profile_write(self):
        engine = MagicMock()
        execute = engine.begin.return_value.__enter__.return_value.exec_driver_sql
        execute.return_value.scalar_one_or_none.side_effect = [{"color": {"красное": 1}}, 1]
        previous = record(engine, uuid4(), "like", "a", recipient="gift")
        self.assertEqual(previous, {"color": {"красное": 1}})
        sql = [call.args[0] for call in execute.call_args_list]
        self.assertIn("INSERT INTO feedback", sql[-1])
        self.assertEqual(execute.call_args.args[1]["recipient"], "gift")
        self.assertFalse(any("UPDATE users" in stmt for stmt in sql))

    def test_unknown_user_or_wine(self):
        engine = MagicMock()
        execute = engine.begin.return_value.__enter__.return_value.exec_driver_sql
        execute.return_value.scalar_one_or_none.side_effect = [None, {}, None]
        with self.assertRaisesRegex(ValueError, "Пользователь"):
            record(engine, uuid4(), "like", "a")
        with self.assertRaisesRegex(ValueError, "каталоге"):
            record(engine, uuid4(), "like", "a")
        self.assertFalse(any("INSERT" in call.args[0] for call in execute.call_args_list))

    @patch("app.personalization.parse_query", return_value=Query())
    def test_unknown_preference_rejected(self, parse):
        with self.assertRaises(ValueError):
            record(None, uuid4(), "preference", reason="не знаю")
        with self.assertRaises(ValueError):
            record(None, uuid4(), "favorite", slug="a", recipient="gift")

    def test_missing_levels_are_not_low(self):
        pref = build_profile([event("dislike", reason="слишком терпкое")], [])
        low = personal_score(wine(taste_profile=profile(tannin_intensity=2)), pref)[0]
        high = personal_score(wine(taste_profile=profile(tannin_intensity=4)), pref)[0]
        self.assertLess(high, .5)
        self.assertGreater(low, .5)
        self.assertEqual(personal_score(wine(), pref), (None, []))

    def test_grapes_split_and_numeric_direction(self):
        row = event(grape_varieties=["Мерло", "Сира"], taste_profile=profile(body=2, acidity=4))
        pref = build_profile([row], [])
        self.assertEqual(pref["grapes"], {"Мерло": .5, "Сира": .5})
        self.assertEqual(pref["levels"], {"body": -.5, "acidity": .5})

    def test_rank_changes_and_explains(self):
        white = dict(event(slug="z", user_rating=4.9), color="белое")
        red = event(slug="a", user_rating=5)
        rows = [red, white]
        self.assertEqual(rank(rows, Query(), profile={})[0]["slug"], "a")
        pref = build_profile([event("preference", reason="люблю белое")], [])
        selected = rank(rows, Query(), profile=pref)
        self.assertEqual(selected[0]["slug"], "z")
        self.assertIn("P", selected[0]["parts"])
        self.assertIn("белое", selected[0]["reasons"][0])
        self.assertEqual(selected[1]["score"], 62.5)
        for recipient in ("gift", "group", "other"):
            result = rank(rows, Query(recipient=recipient), profile=pref)
            self.assertNotIn("P", result[0]["parts"])
            self.assertEqual(result[0]["slug"], "a")

    @patch("app.llm.ask", return_value=Query(recipient="gift"))
    def test_gift_in_message(self, ask):
        self.assertEqual(parse_query("Хочу в подарок красное").recipient, "gift")
        ask.return_value = Query()
        self.assertIsNone(parse_query("Выбираю не в подарок").recipient)

    @patch("app.recommend.load_profile", return_value={"disliked": ["w"]})
    def test_personal_filter_kept_on_relaxation(self, load):
        engine, execute = database([])
        execute.return_value.scalar_one.return_value = 1
        recommend(engine, Query(color="белое", max_price=1200), user_id=uuid4())
        for call in execute.call_args_list:
            sql, params = call.args
            self.assertIn("w.slug <> ALL", sql)
            self.assertEqual(params["disliked"], ["w"])
            self.assertEqual(params["max_price"], 1200)

    @patch("app.recommend.load_profile")
    def test_gift_does_not_read_profile(self, load):
        engine, execute = database([event()])
        result = recommend(engine, Query(recipient="gift"), user_id=uuid4())
        load.assert_not_called()
        self.assertNotIn("P", result["wines"][0]["parts"])
        self.assertNotIn("disliked", execute.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
