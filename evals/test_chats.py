"""Chat regression checks with synthetic messages and a separate PostgreSQL database."""

import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
from fastapi import HTTPException
from psycopg import sql
from psycopg.conninfo import make_conninfo

from app import chats, db, model_api


class MemoryTest(unittest.TestCase):
    def setUp(self):
        admin = self.enterContext(psycopg.connect(db.DATABASE_URL, autocommit=True))
        name = "test_chats_" + uuid4().hex
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        self.addCleanup(admin.execute, sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
        self.enterContext(
            patch.object(db, "DATABASE_URL", make_conninfo(db.DATABASE_URL, dbname=name))
        )
        self.conn = self.enterContext(db.connect())
        self.assertEqual(self.conn.info.dbname, name)
        db.create_tables(self.conn)
        self.enterContext(patch.object(chats, "conn", self.conn))
        self.enterContext(
            patch.object(chats, "run_agent", return_value=[{"type": "text", "text": "Хорошо."}])
        )
        self.enterContext(patch.object(chats, "embed", side_effect=httpx.ReadTimeout("offline")))

    def send(self, key, text, last=0):
        req = chats.Message(text=text, new=not last, last_id=last)
        turn = chats.submit(key, req, model_api.LOCAL, None)["id"]
        for _ in range(200):
            result = chats.read(key, last, model_api.LOCAL)["turns"][0]
            if not result["running"]:
                self.assertEqual(result["error"], "")
                self.assertEqual(result["id"], turn)
                return turn
            time.sleep(0.025)
        self.fail("Chat worker did not finish")

    def test_isolation_and_deletion(self):
        first, second = uuid4(), uuid4()
        last = self.send(first, "Мой город Дюссельдорф")
        self.send(second, "Мой город Псков")
        for i in range(chats.RECENT + 1):
            last = self.send(first, f"Продолжение {i}", last)
        messages = chats.context(first, last + 1, "Какой мой город?")
        self.assertIn("Дюссельдорф", str(messages))
        self.assertNotIn("Псков", str(messages))
        self.assertEqual(len(messages), 2 * chats.RECENT + 1)
        chats.rename(first, "Планы")
        self.assertEqual(chats.listing("Планы")[0]["id"], first)
        self.assertEqual(chats.listing("Дюссельдорф")[0]["id"], first)
        chats.remove(first)
        self.assertEqual(len(chats.listing("")), 1)
        self.assertEqual(
            self.conn.execute("SELECT count(*) n FROM chat_fragments").fetchone()["n"],
            2,
        )

    def test_long_message_and_provider_change(self):
        key = uuid4()
        last = self.send(key, "а " * 700 + "маяк " + "б " * 700)
        self.assertIn("маяк", str(chats.context(key, last + 1, "Где маяк?")))
        remote = model_api.Profile(provider="cloud", url="https://example.com/v1", model="test")
        self.assertTrue(chats.read(key, 0, remote)["confirm"])
        with self.assertRaises(HTTPException) as blocked:
            chats.submit(key, chats.Message(text="Дальше", last_id=last), remote, None)
        self.assertEqual(blocked.exception.status_code, 409)
        with self.assertRaises(HTTPException) as stale:
            chats.submit(key, chats.Message(text="Повтор", last_id=0), model_api.LOCAL, None)
        self.assertEqual(stale.exception.status_code, 409)
        self.assertEqual(len(chats.read(key, 0, model_api.LOCAL)["turns"]), 1)
