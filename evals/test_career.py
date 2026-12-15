"""Career workspace regression tests. No network, external model calls or user records."""

import tempfile
import threading
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
from fastapi import HTTPException
from psycopg import sql
from psycopg.conninfo import make_conninfo

from app import (
    agent,
    alerts,
    background,
    boards,
    db,
    engines,
    jobs,
    matching,
    model_api,
    providers,
    read_cv,
    sources,
    store,
    studio,
    tools,
    tracing,
    workspace,
)


class SourcesTest(unittest.TestCase):
    def test_every_country_fanout(self):
        codes = list(providers.COUNTRIES)
        self.assertEqual(set(codes), set(boards.CATALOG))
        plan = jobs.source_plan(codes, {})
        self.assertEqual(len(set(plan)), 5 * len(codes))
        for code in codes:
            self.assertEqual(len(jobs.source_plan([code], {})), 5)
        # Simulate unavailable direct providers to verify independent fallback per site.
        with (
            patch.object(boards, "adapter", return_value=None),
            patch.object(boards, "direct_page", return_value=None),
            patch.object(providers, "hh", return_value=[]),
            patch.object(providers, "arbeitsagentur", return_value=[]),
            patch.object(boards, "indexed_links", return_value=[]) as index,
        ):
            jobs.fetch(jobs.Search(codes=codes, query="Python"), {}, plan)
            self.assertCountEqual([c.args[-2:] for c in index.call_args_list], plan)
        self.assertEqual(
            jobs.source_plan(codes, {"DE": ["https://www.stepstone.de/"]}),
            [("DE", "https://www.stepstone.de/")],
        )

    def test_employers_and_feed(self):
        def respond(request):
            if request.url.host == "api.lever.co":
                data = [
                    {
                        "text": "Python Developer",
                        "hostedUrl": "https://jobs.lever.co/example/1",
                        "categories": {"location": "Berlin"},
                        "descriptionPlain": "Python",
                    }
                ]
            else:
                data = {
                    "jobs": [
                        {
                            "title": "Python Developer",
                            "absolute_url": "https://job-boards.greenhouse.io/example/2",
                            "location": {"name": "Berlin"},
                            "content": "Python",
                        }
                    ]
                }
            return httpx.Response(200, json=data)

        with httpx.Client(transport=httpx.MockTransport(respond)) as http:
            for domain in ["jobs.lever.co", "job-boards.greenhouse.io"]:
                result = list(
                    sources.custom(http, "Python", "DE", "https://" + domain + "/example")
                )
                self.assertEqual(result[0]["city"], "Berlin")
            rss = b"<rss><channel><item><title>Python Engineer</title><company>Example</company><location>Berlin</location><link>https://example.org/1</link></item></channel></rss>"
            with patch.object(sources, "public_page", return_value=(rss, "https://example.org")):
                self.assertEqual(
                    next(sources.custom(http, "Python", "DE", "https://example.org"))["company"],
                    "Example",
                )

    def test_dedup(self):
        a = providers.job("X", "DE", "https://a.org", "Python", "Example", "Berlin", None)
        b = dict(
            a,
            source="Y",
            url="https://b.org",
            text="Python and SQL in longer description",
        )
        self.assertEqual(list(sources.unique({a["url"]: a, b["url"]: b})), [b["url"]])
        self.assertEqual(len(sources.unique({"x": a, "z": dict(b, city="Bonn")})), 2)


class WorkspaceTest(unittest.TestCase):
    def test_local_api_boundary(self):
        from fastapi.testclient import TestClient

        from app import main

        with patch.object(main, "conn", self.conn):
            client = TestClient(main.app, base_url="http://127.0.0.1:8787")
            self.addCleanup(client.close)
            health = client.get("/healthz")
            self.assertEqual(health.json()["status"], "ok")
            self.assertNotIn("unsafe-eval", health.headers["Content-Security-Policy"])
            self.assertEqual(
                client.get("/healthz", headers={"Host": "outside.test"}).status_code, 400
            )
            self.assertEqual(
                client.post(
                    "/api/vacancies/analyze", headers={"Origin": "https://outside.test"}
                ).status_code,
                403,
            )
            self.assertEqual(client.get("/api/model").headers["Cache-Control"], "no-store")

    def test_agent_explicit_save_once(self):
        command = [{"role": "user", "content": f"Добавь вакансию #{self.id} в отклики"}]
        with patch.object(agent, "call_model", side_effect=AssertionError):
            for _ in range(2):
                events = list(agent.run_agent(command))
                self.assertIn("Работодателю ничего не отправлено", events[-1]["text"])
        self.assertEqual([self.id], [a["vacancy_id"] for a in tools.list_applications()])

    def test_model_cannot_write_or_disclose_resume_via_search(self):
        from langchain_core.messages import AIMessage

        unsafe = AIMessage(
            content="",
            tool_calls=[
                {"name": "add_application", "args": {"vacancy_id": self.id}, "id": "call1"},
                {
                    "name": "search_online",
                    "args": {"query": "sensitive@example.org"},
                    "id": "call2",
                },
            ],
        )
        with (
            patch.object(agent, "call_model", side_effect=[unsafe, AIMessage(content="Готово")]),
            patch.object(agent, "run_tool") as call,
        ):
            list(agent.run_agent([{"role": "user", "content": "Покажи вакансии Python"}]))
            call.assert_not_called()
        self.assertEqual([], tools.list_applications())

    def setUp(self):
        admin = self.enterContext(psycopg.connect(db.DATABASE_URL, autocommit=True))
        name = "test_career_" + uuid4().hex
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        self.addCleanup(admin.execute, sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
        self.enterContext(
            patch.object(db, "DATABASE_URL", make_conninfo(db.DATABASE_URL, dbname=name))
        )
        self.conn = self.enterContext(db.connect())
        self.assertEqual(self.conn.info.dbname, name)
        db.create_tables(self.conn)
        self.conn.execute(db.LIVE_SCHEMA)
        for mod in (
            agent,
            store,
            studio,
            workspace,
            jobs,
            matching,
            engines,
            alerts,
            tools,
            tracing,
        ):
            if hasattr(mod, "conn"):
                self.enterContext(patch.object(mod, "conn", self.conn))
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store, "RESUME_FILE", tmp / "resume.md"))
        self.enterContext(patch.object(alerts, "FILE", tmp / "notify.bin"))
        self.enterContext(patch.object(model_api, "selected", "local"))
        self.enterContext(patch.object(matching, "scores", {}))
        self.enterContext(patch.object(matching, "wake", threading.Event()))
        self.enterContext(patch.object(jobs, "sites_wake", threading.Event()))
        self.row = self.conn.execute("""INSERT INTO vacancies(currency,salary_from,salary_to,title,company,city,format,experience,text,url,country,source,published,seen)
            VALUES('EUR',3000,5000,'Python Engineer','Example','Berlin','гибрид','3','Python SQL Germany English B2','https://example.com/job','DE','Test',now(),now()) RETURNING *""").fetchone()
        self.id = self.row["id"]
        self.conn.execute(
            "UPDATE job_settings SET codes=ARRAY['DE'],ids=ARRAY[%s],auto_hours=0",
            (self.id,),
        )

    def test_search_isolation_and_fallback(self):
        search = jobs.Search(query="Python", codes=["DE"])
        with patch.object(jobs, "fetch", return_value=({}, {"jobboard": "403"}, [])):
            self.assertIn("warning", jobs.refresh(search, True)[1])
        self.assertEqual(jobs.listings()[0]["id"], self.id)
        key = workspace.create_profile(
            workspace.NamedSearch(name="Second", codes=["DE"], query="SQL", auto_hours=0)
        )["id"]
        self.assertEqual(jobs.listings(), [])
        url = "https://www.stepstone.de/"
        jobs.change_site("DE", url)
        self.assertEqual(jobs.source_plan(["DE"], jobs.settings()["custom_sites"]), [("DE", url)])
        jobs.change_site("DE", url, True)
        self.assertEqual(len(jobs.source_plan(["DE"], jobs.settings()["custom_sites"])), 5)
        workspace.select_profile(1)
        workspace.remove_profile(key)
        self.assertEqual(jobs.listings()[0]["id"], self.id)
        self.assertTrue(
            jobs.Filters(city="Berlin", days=1, score=75, salary=4500).accepts(
                self.row, {"score": 80}
            )
        )
        self.assertFalse(jobs.Filters(exclude="Example").accepts(self.row, None))

    def test_memory_six_axes_and_restart(self):
        store.RESUME_FILE.write_text("Test resume", encoding="utf8")
        memory = workspace.Memory(
            languages="English B1", mode="гибрид", salary=2800, currency="EUR"
        )
        workspace.set_memory(memory)
        self.assertNotIn("cloud", workspace.memory())
        parts = {"skills": 50, "experience": 20, "duties": 30}
        with patch.object(matching, "evaluate", return_value={self.id: parts}) as evaluate:
            matching.worker(threading.Event(), once=True)
            result = matching.scores[self.id]
            self.assertEqual(len(result["axes"]), 6)
            self.assertEqual(result["score"], 90)
            self.assertEqual(result["axes"]["Языки"], [0, 10])
            matching.invalidate()
            matching.worker(threading.Event(), once=True)
            self.assertEqual(matching.scores[self.id], result)
            evaluate.assert_called_once()
            workspace.set_memory(workspace.Memory())
            matching.worker(threading.Event(), once=True)
            self.assertEqual(evaluate.call_count, 2)
            self.assertEqual(matching.scores[self.id]["score"], 100)
            self.assertEqual(len(matching.scores[self.id]["axes"]), 3)

    def test_versions_export_and_guard(self):
        original = "Разработчик Python, тестирование приложений в компании Example"
        store.RESUME_FILE.write_text(original, encoding="utf8")
        with patch.object(
            model_api,
            "structured",
            return_value=studio.DraftOutput(content="Неподтверждённый опыт 1998", review="ATS"),
        ):
            draft = studio.draft(studio.Draft(kind="cv", vacancy_id=self.id), model_api.LOCAL)
            self.assertEqual(draft["content"], original)
            self.assertIn("1998", draft["review"])
        doc = studio.save(studio.Version(**draft))
        for fmt, parse in [("docx", read_cv.docx), ("pdf", read_cv.pdf)]:
            self.assertIn("Разработчик Python", parse(studio.export(doc["id"], fmt).body))
        self.assertEqual(store.resume(), original)

    def test_board_history_reminders_dashboard(self):
        workspace.favorite(self.id, True)
        self.assertTrue(workspace.favorites()[0]["favorite"])
        key = tools.add_application(vacancy_id=self.id)["added"]["id"]
        self.assertEqual(tools.add_application(vacancy_id=self.id)["existing"], key)
        a = workspace.stage(
            key,
            workspace.Stage(
                status="sent",
                contact="HR",
                remind_at=datetime.now(UTC) - timedelta(minutes=1),
            ),
        )
        self.assertIsNotNone(a["applied_at"])
        workspace.stage(key, workspace.Stage(status="interview"))
        workspace.stage(key, workspace.Stage(status="offer"))
        self.assertEqual(workspace.dashboard()["funnel"], {"sent": 1, "interviews": 1})
        alerts.tick()
        alerts.tick()
        self.assertEqual(len(workspace.inbox()["items"]), 1)
        self.assertEqual(workspace.inbox()["items"][0]["delivery"], "inbox")

    def test_telegram_setup(self):
        login = alerts.Credentials(token="123456:" + "b" * 32)
        with self.assertRaisesRegex(alerts.SetupError, "Chat ID"):
            alerts.configure(alerts.Rules(telegram=True), login)
        self.assertFalse(alerts.FILE.exists())
        with patch.object(alerts, "telegram") as api:
            api.side_effect = [{"username": "ExampleBot"}, {"url": ""}]
            link = alerts.telegram_setup(login)
            code = link["code"]
            api.side_effect = None
            msg = {
                "date": datetime.now(UTC).timestamp(),
                "text": "/start " + code,
                "from": {"id": 123},
                "chat": {"id": 123, "type": "private"},
            }
            api.return_value = [
                {"message": {**msg, "text": "/start unknown"}},
                {"message": {**msg, "chat": {"type": "group", "id": 123}}},
            ]
            with self.assertRaises(alerts.SetupError):
                alerts.telegram_setup(login, code)
            api.return_value = [{"message": msg}]
            self.assertEqual(alerts.telegram_setup(login, code), {"chat": "123"})
            with self.assertRaises(alerts.SetupError):
                alerts.telegram_setup(login, code)
            self.assertNotIn("sendMessage", [c.args[1] for c in api.call_args_list])

    def test_telegram_rejection_redacted(self):
        login = alerts.Credentials(token="123456:" + "c" * 32, chat="456")
        with patch.object(
            alerts.httpx,
            "post",
            return_value=httpx.Response(401, json={"ok": False, "error_code": 401}),
        ):
            with self.assertRaises(alerts.SetupError) as raised:
                alerts.configure(alerts.Rules(telegram=True), login)
            self.assertNotIn(login.token, str(raised.exception))
            self.assertFalse(alerts.FILE.exists())

    def test_channel_payloads(self):
        rules = alerts.Rules(
            enabled=True, hour=0, threshold=80, telegram=True, email=True, desktop=True
        )
        login = alerts.Credentials(
            token="123456:" + "a" * 32,
            chat="1",
            smtp="mail.example.org",
            user="test@example.org",
            password="test",
            recipient="user@example.org",
        )
        with (
            patch.object(alerts, "credentials", return_value=login),
            patch.object(alerts.httpx, "post") as send,
            patch.object(alerts.smtplib, "SMTP_SSL") as smtp,
            patch.object(alerts.subprocess, "run") as desktop,
        ):
            send.return_value = httpx.Response(200, json={"ok": True, "result": {"id": 1}})
            alerts.configure(rules, login)
            self.assertTrue(send.call_args.args[0].endswith("/getChat"))
            send.reset_mock()
            matching.scores[self.id] = {"score": 79}
            alerts.tick()
            send.assert_not_called()
            matching.scores[self.id] = {"score": 85}
            alerts.tick()
            alerts.tick()
            send.assert_called_once()
            self.assertIn("85%", send.call_args.kwargs["json"]["text"])
            smtp.return_value.__enter__.return_value.send_message.assert_called_once()
            desktop.assert_called_once()

    def test_scheduler_standby(self):
        with (
            db.connect() as control,
            patch.object(model_api, "load", return_value=({}, "local")),
            patch.object(model_api, "profiles", {}),
            patch.object(jobs, "refresh") as refresh,
        ):
            self.conn.execute("UPDATE job_settings SET auto_hours=1")
            self.conn.execute("SELECT pg_advisory_lock_shared(%s)", (jobs.API_MARKER,))
            self.assertFalse(background.cycle(control))
            refresh.assert_not_called()
            self.conn.execute("SELECT pg_advisory_unlock_shared(%s)", (jobs.API_MARKER,))
            self.assertTrue(background.cycle(control))
            refresh.assert_called_once()

    def test_memory_cloud_consent(self):
        from langchain_core.messages import AIMessage, HumanMessage

        remote = model_api.Profile(provider="cloud", url="https://example.org", model="remote")
        state = {"messages": [HumanMessage(content="Test")]}
        with (
            patch.object(model_api, "active", return_value=remote),
            patch.object(model_api, "remote") as client,
        ):
            invoke = client.return_value.__enter__.return_value.bind_tools.return_value.invoke
            invoke.return_value = AIMessage(content="Ready")
            for consent in [False, True, False]:
                workspace.set_memory(workspace.Memory(cities="TEST_CITY", cloud=consent))
                agent.call_model(state, {"configurable": {"model_revision": "test"}})
                self.assertEqual("TEST_CITY" in invoke.call_args.args[0][0].text, consent)

    def test_archived_favorite(self):
        workspace.favorite(self.id, True)
        self.conn.execute("UPDATE vacancies SET seen=now()-interval '30 days'")
        self.assertEqual(jobs.listings(), [])
        self.assertIn("Python", tools.get_vacancy(self.id))
        self.assertIn("added", tools.add_application(vacancy_id=self.id))

    def test_agent_search_custom_and_restore(self):
        url = "https://www.stepstone.de/"
        jobs.change_site("DE", url)
        with patch.object(jobs, "fetch", return_value=({}, {}, [])) as fetch:
            tools.run_tool("search_online", {"query": "SQL"})
            self.assertEqual(fetch.call_args.args[2], [("DE", url)])
            jobs.change_site("DE", url, True)
            tools.run_tool("search_online", {"query": "Python"})
            self.assertEqual(len(fetch.call_args.args[2]), 5)

    def test_engine_routing_pricing(self):
        with patch.object(engines, "equipment", return_value={"models": ["test"]}):
            workspace.configure_engines(workspace.Routing(scoring="test", rates={"test": (2, 3)}))
        self.assertEqual(model_api.for_task("scoring").model, "test")
        remote = model_api.Profile(provider="cloud", url="https://example.org", model="remote")
        self.assertEqual(model_api.for_task("scoring", remote), remote)
        tracing.log_step("test", 1, "test", {"input_tokens": 1000, "output_tokens": 1000}, [], 3)
        self.assertAlmostEqual(tracing.spent_today(), 0.005)

    def test_interview_modes_and_double_submit(self):
        with patch.object(
            model_api,
            "structured",
            return_value=studio.Coaching(question="Was ist SQL?", feedback="Gut", score=90),
        ):
            for mode in ("HR", "Техническое", "Переговоры о зарплате"):
                i = studio.practice(
                    studio.Practice(vacancy_id=self.id, language="Deutsch", mode=mode),
                    model_api.LOCAL,
                )
                req = studio.Practice(
                    vacancy_id=self.id,
                    session=i["id"],
                    answer="SQL",
                    step=1,
                    finish=True,
                )
                self.assertIn("90/100", studio.practice(req, model_api.LOCAL)["feedback"])
                with self.assertRaises(HTTPException):
                    studio.practice(req, model_api.LOCAL)
