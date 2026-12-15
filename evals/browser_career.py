"""Run with python -m evals.browser_career from the local application folder."""

import os
import socket
import threading
import time
import uuid
from pathlib import Path
from unittest.mock import patch

import psycopg
from dotenv import load_dotenv
from psycopg import sql
from psycopg.conninfo import make_conninfo

load_dotenv(".env")
admin = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
dbname = "test_chat_" + uuid.uuid4().hex[:12]
admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
os.environ["DATABASE_URL"] = make_conninfo(os.environ["DATABASE_URL"], dbname=dbname)
try:
    from app import chats, main, model_api, store

    assert store.conn.info.dbname == dbname
    store.RESUME_FILE = Path(".runtime") / (dbname + ".md")
    assert not store.RESUME_FILE.exists()
    model_api.profiles, model_api.selected = {}, "local"
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    from app import alerts, studio

    def fake_bot(token, method, **kwargs):
        if method == "getMe":
            return {"username": "ExampleBot"}
        if method == "getWebhookInfo":
            return {"url": ""}
        if method == "getUpdates":
            return [
                {
                    "message": {
                        "date": time.time(),
                        "text": "/start " + next(iter(alerts._links)),
                        "from": {"id": 123},
                        "chat": {"id": 123, "type": "private"},
                    }
                }
            ]
        if method == "getChat":
            return {"id": 123}
        raise AssertionError(method)

    alerts.telegram = fake_bot
    alerts.FILE = Path(".runtime") / (dbname + ".dpapi")
    assert not alerts.FILE.exists()
    alerts.credentials = lambda login=None: login or alerts.Credentials()

    store.conn.execute(
        """INSERT INTO vacancies (currency,title,company,city,format,experience,text,url,country,source,published,seen) VALUES('EUR','Python Engineer','IT Team','Berlin','гибрид','3','Python SQL','https://example.com/job','DE','Test',now(),now())"""
    )
    store.conn.execute("UPDATE job_settings SET ids=ARRAY[1001],codes=ARRAY['DE'],auto_hours=0")

    def fake(profile, schema, messages, **kwargs):
        if schema == studio.DraftOutput:
            return studio.DraftOutput(
                content="Профессиональное резюме специалиста Python SQL",
                review="Проверено",
            )
        if schema == studio.Coaching:
            return studio.Coaching(
                question="Какие задачи решали?", score=75, feedback="Уточните детали"
            )
        raise AssertionError(schema)

    main.model_api.structured = fake
    chats.embed = lambda texts, **kw: [[0.1] * 1024 for _ in texts]
    main.resume = lambda: "Тестовое резюме Python"
    studio.resume = main.resume
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(main.app, log_level="error", lifespan="off"))

    def canned(messages, rev):
        yield {"type": "tool_call", "name": "search_online", "input": {"query": "IT"}}
        yield {
            "type": "tool_result",
            "name": "search_online",
            "output": "link",
            "report": {
                "count": 1,
                "sources": {"board": 1, "other": "403"},
                "examples": {
                    "board": {
                        "id": 1001,
                        "url": "https://example.com/job",
                        "title": "Python",
                        "company": "IT Team",
                    }
                },
                "links": [],
            },
        }
        yield {"type": "text", "text": "Ответ"}
        time.sleep(1.7)
        yield {
            "type": "text",
            "text": " " + messages[0]["content"] + " https://example.com/job",
        }

    try:
        with patch.object(chats, "run_agent", canned):
            worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            worker.start()
            for i in range(100):
                if server.started:
                    break
                time.sleep(0.1)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="chrome", headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.set_default_timeout(9000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on(
                    "response",
                    lambda r: errors.append((r.status, r.url)) if r.status >= 400 else None,
                )
                try:
                    page.goto(f"http://127.0.0.1:{port}/")

                    def tab(n):
                        page.click("[data-tab=" + n + "]")

                    page.wait_for_selector("#vacancies li .title")
                    if os.getenv("WORLDJOBHR_PREVIEW") == "1":
                        page.screenshot(path="docs/workspace.png")
                    tab("home")
                    page.wait_for_selector(".metrics")
                    tab("stats")
                    page.wait_for_selector("#tab-stats .metrics")
                    tab("memory")
                    page.fill("#m-cities", "Berlin")
                    page.click("#save-memory")
                    page.wait_for_selector("#feedback")
                    tab("vacancies")
                    page.click(".star")
                    page.wait_for_selector("#vacancies [data-star=true]")
                    tab("favorites")
                    page.click("#favorites .title")
                    page.click("#favorites [data-act=save]")
                    page.wait_for_selector("#apps-count:not(:empty)")
                    tab("applications")
                    page.drag_and_drop(
                        "#applications section:first-child li .title",
                        "#applications section:nth-child(2)",
                    )
                    page.wait_for_selector("#applications section:nth-child(2) li")
                    page.select_option("#applications li select", "interview")
                    page.click("#applications section:nth-child(3) li button")
                    page.fill("#a-note", "Новая заметка")
                    page.click("#update-card")
                    page.wait_for_selector("#applications .note")
                    tab("vacancies")
                    page.click("#vacancies .title")
                    page.click("#vacancies [data-act=cv]")
                    page.click("#generate-doc")
                    page.click("#save-doc")
                    page.wait_for_selector("#versions a")
                    for fmt in ("pdf", "docx"):
                        r = page.request.get(f"http://127.0.0.1:{port}/api/materials/1/{fmt}")
                        print(fmt, r.status, len(r.body()), flush=True)
                        assert r.status == 200
                    tab("practice")
                    page.click("#begin")
                    page.fill("#train-answer", "Python")
                    page.click("#finish-train")
                    page.wait_for_selector("#training h3")
                    page.goto(f"http://127.0.0.1:{port}/#telegram")
                    page.wait_for_selector("#l-token:visible")
                    page.wait_for_selector("#save-rules")
                    page.check("#r-telegram")
                    page.fill("#l-token", "123456:" + "b" * 32)
                    page.click("#tg-connect")
                    expect(page.locator("#tg-qr")).to_be_visible()
                    assert page.locator("#tg-qr").evaluate(
                        "img => img.decode().then(() => img.naturalWidth > 160)"
                    )
                    page.click("#tg-manual summary")
                    page.wait_for_selector("#tg-link")
                    page.evaluate(
                        "Object.defineProperty(navigator,'clipboard',{value:{writeText:async t=>{window.testCopy=t}}})"
                    )
                    page.click("#tg-copy")
                    copied = page.evaluate("window.testCopy")
                    assert (
                        copied
                        == "/start "
                        + page.locator("#tg-link").get_attribute("href").split("?start=")[1]
                    )
                    assert page.input_value("#l-token") not in copied
                    assert (
                        page.locator("#tg-link")
                        .get_attribute("href")
                        .startswith("https://t.me/ExampleBot?start=")
                    )
                    page.click("#tg-finish")
                    expect(page.locator("#l-chat")).to_have_value("123")
                    page.once("dialog", lambda dlg: dlg.accept())
                    with page.expect_response(
                        lambda r: r.url.endswith("/api/inbox") and r.request.method == "PUT"
                    ) as saved:
                        page.click("#save-rules")
                    assert saved.value.status == 200
                    assert saved.value.json()["rules"]["telegram"]
                    print("Telegram pairing PASS", flush=True)
                    tab("engines")
                    page.wait_for_selector("#eng-scoring")
                    tab("sources")
                    page.wait_for_selector("#site-list")
                    expect(page.locator("#site-list li")).to_have_count(5)
                    page.click("#add-site")
                    page.fill("#site-url", "https://www.stepstone.de/")
                    page.click("#save-site")
                    expect(page.locator("#site-list li")).to_have_count(1)
                    page.click("#site-list li button")
                    expect(page.locator("#site-list li")).to_have_count(5)
                    print("New tabs PASS", flush=True)
                    tab("chats")
                    page.fill("#input", "Чат один")
                    page.click("#send")
                    page.wait_for_selector(".msg.user")
                    page.reload()
                    page.wait_for_selector("#tab-chats:not(.hidden)")
                    page.wait_for_selector(".msg.assistant a")
                    assert page.locator(".msg.user").count() == 1
                    assert page.locator(".tool").count() == 1
                    assert (
                        page.locator(".tool .search-results a").first.get_attribute("href")
                        == "https://example.com/job"
                    )
                    assert "403" in page.locator(".tool .unavailable").inner_text()
                    assert (
                        page.locator(".msg.assistant a").first.get_attribute("href")
                        == "https://example.com/job"
                    )
                    page.click('[aria-label="Переименовать чат"]')
                    page.fill("#rename-chat", "Мой диалог")
                    page.click("#accept-action")
                    page.wait_for_selector('.open-chat strong:has-text("Мой диалог")')
                    page.click("#new-chat")
                    page.fill("#input", "Чат номер два")
                    page.press("#input", "Enter")
                    page.wait_for_selector('.open-chat strong:has-text("Чат номер два")')
                    page.click('.open-chat:has-text("Мой диалог")')
                    page.wait_for_selector('#chat-title:has-text("Мой диалог")')
                    page.fill("#input", "Вспомни")
                    page.click("#send")
                    page.wait_for_selector(".msg.assistant:nth-of-type(4)")
                    page.wait_for_selector("#send:enabled")
                    print(
                        "Dialogue:",
                        page.locator(".msg").all_text_contents(),
                        flush=True,
                    )
                    assert page.locator(".msg.assistant").count() == 2
                    assert "Чат один" in page.locator(".msg.assistant").last.text_content()
                    assert "Чат номер два" not in page.locator("#messages").text_content()
                    page.reload()
                    page.wait_for_selector('#chat-title:has-text("Мой диалог")')
                    assert page.locator(".msg.assistant").count() == 2
                    page.fill("#chat-search", "Вспомни")
                    expect(page.locator(".open-chat")).to_have_count(1)
                    page.click('[aria-label="Удалить чат"]')
                    page.click("#accept-action")
                    page.wait_for_selector('#chat-title:has-text("Новый чат")')
                    page.fill("#chat-search", "")
                    page.wait_for_selector('.open-chat:has-text("Чат номер два")')
                    page.click(".open-chat")
                    page.wait_for_selector(".msg.assistant a")
                    assert page.locator(".msg.user").count() == 1
                    page.fill("#input", "Остановить ответ")
                    page.click("#send")
                    page.wait_for_selector("#stop-turn:visible")
                    page.click("#stop-turn")
                    page.wait_for_selector(".chat-failure")
                    page.set_viewport_size({"width": 375, "height": 750})
                    print(
                        "mobile width",
                        page.evaluate("document.documentElement.scrollWidth"),
                        flush=True,
                    )
                    assert page.evaluate("document.documentElement.scrollWidth") <= 375
                    assert not errors, errors
                    print("UI PASS", flush=True)
                except Exception:
                    print(
                        "errors",
                        errors,
                        page.locator("body").inner_text()[-650:],
                        flush=True,
                    )
                    raise
                finally:
                    browser.close()
    finally:
        server.should_exit = True
        worker.join(timeout=3)
finally:
    if "store" in globals():
        store.conn.close()
    admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))
    admin.close()
