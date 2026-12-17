import json
import unittest
from unittest.mock import MagicMock, patch

import requests

from app.embeddings import DIMENSIONS, MODEL, embed
from app.search import search
from pipeline.embeddings import run, wine_text

VECTOR = [1.0] + [0.0] * (DIMENSIONS - 1)


def wine(slug="a", dims=None):
    return dict(slug=slug, revision="10", name="Тест", winery="Винодельня", region="Кубань",
                color="красное", sweetness="сухое", grape_varieties=["Сира"],
                food_pairings=["Мясо и стейки"], description="В аромате вишня.", dims=dims)


def database(rows):
    engine = MagicMock()
    read = engine.connect.return_value.__enter__.return_value.exec_driver_sql
    read.return_value.mappings.return_value.all.return_value = rows
    write = engine.begin.return_value.__enter__.return_value.exec_driver_sql
    write.return_value.rowcount = 1
    return engine, read, write


class EmbeddingTests(unittest.TestCase):
    def test_document(self):
        row = wine()
        row["price"] = 1234
        text = wine_text(row)
        for part in ("красное сухое", "Сира", "Мясо и стейки", row["description"]):
            self.assertIn(part, text)
        self.assertNotIn("1234", text)
        row.update(description=None, grape_varieties=[], food_pairings=[])
        self.assertIn("Кубань", wine_text(row))
        self.assertNotIn("None", wine_text(row))

    @patch("app.embeddings.requests.post")
    def test_batch_request(self, post):
        post.return_value.json.return_value = {"embeddings": [VECTOR, VECTOR]}
        self.assertEqual(embed(["a", "b"]), [VECTOR, VECTOR])
        self.assertTrue(post.call_args.args[0].endswith("/api/embed"))
        self.assertEqual(post.call_args.kwargs["json"],
                         {"model": MODEL, "input": ["a", "b"], "truncate": False})

    @patch("app.embeddings.requests.post")
    def test_invalid_response(self, post):
        for result in ([], {}, {"embeddings": [VECTOR, VECTOR]},
                       {"embeddings": [[1.0]]}, {"embeddings": [[0] * DIMENSIONS]},
                       {"embeddings": [[float("nan")] + VECTOR[1:]]},
                       {"embeddings": [[True] + VECTOR[1:]]}):
            post.return_value.json.return_value = result
            with self.subTest(result=type(result)), self.assertRaises(RuntimeError):
                embed(["запрос"])

    @patch("app.embeddings.requests.post")
    def test_unavailable_model_and_timeout(self, post):
        post.return_value.status_code = 404
        with self.assertRaisesRegex(RuntimeError, "ollama pull"):
            embed(["текст"])
        post.side_effect = requests.Timeout()
        with self.assertRaisesRegex(RuntimeError, "Ollama"):
            embed(["текст"])

    @patch("pipeline.embeddings.embed")
    def test_resume_and_limit(self, encode):
        engine, _, write = database([wine("a", DIMENSIONS), wine("b", 3), wine("c")])
        encode.return_value = [VECTOR]
        self.assertEqual(run(engine, limit=1), 1)
        batch = json.loads(write.call_args.args[1]["rows"])
        self.assertEqual(batch, [{"slug": "b", "revision": "10", "vec": json.dumps(VECTOR)}])

    @patch("pipeline.embeddings.embed")
    def test_finished_and_refresh(self, encode):
        engine, _, write = database([wine("a", DIMENSIONS)])
        self.assertEqual(run(engine), 0)
        encode.assert_not_called()
        write.assert_not_called()
        encode.return_value = [VECTOR]
        self.assertEqual(run(engine, refresh=True), 1)

    @patch("pipeline.embeddings.embed")
    def test_failed_second_batch(self, encode):
        engine, _, write = database([wine("a"), wine("b"), wine("c")])
        write.return_value.rowcount = 2
        encode.side_effect = [[VECTOR, VECTOR], RuntimeError("timeout")]
        with self.assertRaisesRegex(RuntimeError, "timeout"):
            run(engine, batch_size=2)
        write.assert_called_once()
        engine.begin.return_value.__exit__.assert_called_once_with(None, None, None)

    @patch("pipeline.embeddings.embed", return_value=[VECTOR])
    def test_changed_card(self, encode):
        engine, _, write = database([wine()])
        write.return_value.rowcount = 0
        with self.assertRaisesRegex(RuntimeError, "изменилась"):
            run(engine)

    @patch("app.embeddings.requests.post")
    def test_query_vector_and_limit(self, post):
        post.return_value.json.return_value = {"embeddings": [VECTOR]}
        hits = [{"slug": "a", "similarity": 0.9, "indexed": 5}]
        engine, read, _ = database(hits)
        self.assertEqual(search(engine, "ягоды", 1), hits)
        prompt = post.call_args.kwargs["json"]["input"][0]
        self.assertTrue(prompt.startswith("Instruct: "))
        self.assertTrue(prompt.endswith("\nQuery: ягоды"))
        sql, params = read.call_args.args
        self.assertIn("<=>", sql)
        self.assertIn("WHERE active", sql)
        self.assertIn("ORDER BY similarity DESC, slug", sql)
        self.assertEqual(params, {"query": json.dumps(VECTOR), "dims": DIMENSIONS, "limit": 1})

    @patch("app.embeddings.requests.post")
    def test_empty_and_bad_arguments(self, post):
        engine, _, _ = database([])
        with self.assertRaises(RuntimeError):
            run(engine)
        for bad in (lambda: run(engine, batch_size=0), lambda: run(engine, limit=-1),
                    lambda: search(engine, "  "), lambda: search(engine, "ягоды", 0)):
            with self.assertRaises(ValueError):
                bad()
        post.assert_not_called()
        post.return_value.json.return_value = {"embeddings": [VECTOR]}
        self.assertEqual(search(engine, "ягоды"), [])


if __name__ == "__main__":
    unittest.main()
