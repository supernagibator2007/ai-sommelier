"""HTTP-контракт сайта. Не требует PostgreSQL, браузера или Ollama."""
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
from sqlalchemy.exc import SQLAlchemyError

from app import api
from app.dialogue import merge
from app.llm import Query


class WebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.uid, self.cid = uuid4(), uuid4()
        self.path = f"/api/chats/{self.cid}"
        self.db = self.enterContext(patch("app.api.engine"))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://test",
            headers={"X-User-ID": str(self.uid)}))

    async def test_page(self):
        response = await self.client.get("/")
        self.assertIn("Мне есть 18 лет", response.text)
        for file in ("app.js", "style.css", "vineyard.svg"):
            self.assertEqual((await self.client.get("/static/" + file)).status_code, 200)
        self.assertEqual((await self.client.get("/static/database.py")).status_code, 404)

    async def test_invalid_input(self):
        for body in ({"text": "   "}, {"text": "x"*2001}, {"text": "Вино", "action": "like"}):
            r = await self.client.post(self.path + "/messages", json=body)
            self.assertEqual(r.status_code, 422)
        self.db.begin.assert_not_called()

    async def test_owner(self):
        self.db.connect.return_value.__enter__.return_value.exec_driver_sql.return_value.scalar_one_or_none.return_value = None
        response = await self.client.get(self.path)
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("messages", response.json())

    async def test_service_error(self):
        for error in (SQLAlchemyError("secret"), RuntimeError("secret")):
            with patch("app.api.agent.chat", side_effect=error):
                r = await self.client.post(self.path + "/messages", json={"text":"Вино"})
                self.assertEqual(r.status_code, 503)
                self.assertNotIn("secret", r.text)

    async def test_control(self):
        conn = MagicMock()
        conn.exec_driver_sql.return_value.scalar_one.return_value = 11
        state = {"options":{"region":2}, "filters":{"region":"Самара","max_price":1500,"in_stock":True}}
        plans = []

        def command(*args, control):
            plans.append(control(conn, state))

        with patch("app.api.agent.chat", side_effect=command):
            for request, code in (({"action":"relax", "field":"max_price"}, 400),
                                  ({"action":"more","last_id":9}, 409),
                                  ({"action":"more","count":10}, 200),
                                  ({"action":"relax","field":"region"}, 200)):
                r = await self.client.post(self.path + "/controls", json={"last_id":11, **request})
                self.assertEqual(r.status_code, code)
        self.assertEqual((plans[0].action, plans[0].limit), ("more",10))
        q = merge(state["filters"], plans[1].changes, plans[1].clear)
        self.assertEqual(q, Query(max_price=1500,in_stock=True))

    async def test_reactions_check_recipient_and_message(self):
        execute = self.db.connect.return_value.__enter__.return_value.exec_driver_sql
        body = dict(slug="wine", message_id=15, action="like")
        with patch("app.api.record") as record:
            for cards, status in ((None,404),([{"slug":"another"}],404),
                                  ([{"slug":"wine","recipient":"gift"}],400),
                                  ([{"slug":"wine"}],400),
                                  ([{"slug":"wine","recipient":"self"}],200)):
                execute.return_value.scalar_one_or_none.return_value = cards
                r = await self.client.post(self.path + "/ratings",json=body)
                self.assertEqual(r.status_code,status)
            record.assert_called_once_with(self.db,self.uid,"like","wine",reason=None)
        self.assertEqual(execute.call_args.args[1],dict(uid=str(self.uid),cid=str(self.cid),mid=15))
