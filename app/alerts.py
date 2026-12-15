"""Local inbox, opt-in channels and scheduled reminders."""

import base64
import hashlib
import io
import logging
import os
import re
import secrets
import smtplib
import ssl
import subprocess
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

import httpx
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app import matching
from app.store import conn

log = logging.getLogger(__name__)
FILE = Path(".runtime/notifications.dpapi")


class Rules(BaseModel):
    enabled: bool = False
    threshold: int = Field(default=80, ge=0, le=100)
    hour: int = Field(default=9, ge=0, le=23)
    desktop: bool = False
    telegram: bool = False
    email: bool = False


class Credentials(BaseModel):
    token: str = ""
    chat: str = ""
    smtp: str = ""
    user: str = ""
    password: str = ""
    recipient: str = ""


def credentials(value=None):
    if os.name != "nt":
        return Credentials()
    import win32crypt

    if value is not None:
        secret = win32crypt.CryptProtectData(
            value.model_dump_json().encode(), "Career Alerts", None, None, None, 1
        )
        tmp = FILE.with_suffix(".tmp")
        tmp.write_bytes(secret)
        tmp.replace(FILE)
    if not FILE.exists():
        return Credentials()
    return Credentials.model_validate_json(
        win32crypt.CryptUnprotectData(FILE.read_bytes(), None, None, None, 1)[1]
    )


class SetupError(ValueError):
    """Only fixed, user-facing messages. Do not propagate provider error text."""


def telegram(token, method, **body):
    if not re.fullmatch(r"[0-9]{5,20}:[A-Za-z0-9_-]{20,100}", token):
        raise SetupError("Проверьте токен бота из @BotFather.")
    try:
        reply = httpx.post(
            f"https://api.telegram.org/bot{token}/{method}",
            json=body,
            timeout=15,
            follow_redirects=False,
            trust_env=False,
        )
        data = reply.json()
    except (httpx.HTTPError, ValueError):
        raise SetupError("Нет ответа от Telegram. Проверьте соединение и повторите.") from None
    if reply.is_success and data.get("ok"):
        return data["result"]
    code = data.get("error_code", reply.status_code)
    if code == 401 or code == 404:
        raise SetupError("Telegram отклонил токен. Проверьте его в @BotFather.")
    if code == 409:
        raise SetupError("Бот уже получает сообщения в другом приложении. Введите Chat ID вручную.")
    if code == 429:
        raise SetupError("Telegram временно ограничил запросы. Повторите позже.")
    if method == "getChat" or code == 403:
        raise SetupError("Чат недоступен. Откройте бота, нажмите «Запустить» и проверьте Chat ID.")
    raise SetupError("Telegram отклонил запрос. Проверьте настройки бота.")


def pairing_qr(bot, code):
    """Render the deep link locally. No token or third-party QR service."""
    from PIL import Image, ImageOps
    from reportlab.graphics.barcode.qrencoder import QRCode, QRErrorCorrectLevel

    qr = QRCode(None, QRErrorCorrectLevel.M)
    qr.addData(f"https://t.me/{bot}?start={code}")
    qr.make()
    side = qr.getModuleCount()
    image = Image.new("L", (side, side))
    image.putdata([0 if pixel else 255 for row in qr.modules for pixel in row])
    image = ImageOps.expand(image, border=4, fill=255)
    buffer = io.BytesIO()
    image.resize(((side + 4 * 2) * 6,) * 2, Image.Resampling.NEAREST).save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


_links = {}


def telegram_setup(login, code=""):
    token = login.token.strip()
    if not token:
        token = credentials().token
    fingerprint = hashlib.sha256(token.encode()).digest()
    now = time.monotonic()
    for key, (_, start) in list(_links.items()):
        if now - start > 600:
            _links.pop(key, None)
    if code:
        if not isinstance(code, str) or _links.get(code, (None,))[0] != fingerprint:
            raise SetupError("Получите новую ссылку на бота.")
        updates = telegram(token, "getUpdates", timeout=0, limit=100)
        for event in updates:
            message = event.get("message", {})
            chat = message.get("chat", {})
            if (
                chat.get("type") == "private"
                and message.get("text", "").strip() == "/start " + code
                and message.get("date", 0) >= time.time() - 600
                and chat.get("id") == message.get("from", {}).get("id")
                and chat.get("id")
            ):
                if not _links.pop(code, None):
                    raise SetupError("Привязка уже подтверждена.")
                return {"chat": str(chat["id"])}
        raise SetupError(
            "Запуск пока не найден. Отправьте боту команду целиком вместе с кодом и повторите подтверждение. Если бот занят другим приложением, укажите Chat ID вручную."
        )
    name = telegram(token, "getMe")["username"]
    if login.chat.strip():
        telegram(token, "getChat", chat_id=login.chat.strip())
        return {"bot": name, "verified": True}
    if telegram(token, "getWebhookInfo").get("url"):
        raise SetupError("Для бота настроен webhook. Введите Chat ID вручную.")
    code = secrets.token_urlsafe(24)
    _links[code] = (fingerprint, now)
    return {"bot": name, "code": code, "qr": pairing_qr(name, code)}


def configure(rules, login):
    saved = credentials() if login or rules.email or rules.telegram else None
    if login:
        changes = {k: v for k, v in login.model_dump().items() if v}
        if login.token and login.token != saved.token and not login.chat:
            changes["chat"] = ""
        if (
            login.smtp and login.smtp != saved.smtp or login.user and login.user != saved.user
        ) and not login.password:
            changes["password"] = ""
        saved = saved.model_copy(update=changes)
    if rules.email and not (saved.user and saved.password and saved.recipient and saved.smtp):
        raise SetupError("Заполните настройки SMTP")
    if rules.telegram and not (saved.token and saved.chat):
        raise SetupError(
            "Нужны токен бота и Chat ID получателя. Нажмите «Подключить Telegram» и откройте ссылку."
        )
    if rules.telegram and login and (login.token or login.chat):
        telegram(saved.token, "getChat", chat_id=saved.chat)
    if login:
        credentials(saved)
    conn.execute("UPDATE personal SET alerts=%s WHERE id=1", (Jsonb(rules.model_dump()),))


def collect(rules):
    from app.jobs import Filters

    for row in conn.execute(
        """SELECT id,position,company,remind_at,vacancy_id FROM applications WHERE remind_at<=now()"""
    ).fetchall():
        conn.execute(
            """INSERT INTO notices(event_key,message,vacancy_id) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING""",
            (
                f"due-{row['id']}-{row['remind_at'].timestamp()}",
                f"Напоминание · {row['position']} · {row['company']}",
                row["vacancy_id"],
            ),
        )
    if rules.enabled and datetime.now().hour >= rules.hour:
        for row in conn.execute("""SELECT v.id,title,company,v.city,v.format,v.salary_from,v.salary_to,v.currency,v.published,s.filters,s.name
            FROM active_jobs v JOIN job_settings s ON v.id=ANY(s.ids) AND v.country=ANY(s.codes)
            WHERE v.first_seen>now()-interval '7 days' AND NOT EXISTS(SELECT FROM applications a WHERE a.vacancy_id=v.id)""").fetchall():
            fit = matching.scores.get(row["id"])
            if (
                not fit
                or fit["score"] < rules.threshold
                or not Filters(**row["filters"]).accepts(row, fit)
            ):
                continue
            conn.execute(
                "INSERT INTO notices(event_key,message,vacancy_id) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                (
                    f"job-{row['id']}",
                    f"{row['name']} · {fit['score']}% · {row['title']} · {row['company']}",
                    row["id"],
                ),
            )


def deliver(rules, items):
    digest = "\n".join(f"#{r['vacancy_id'] or '—'} {r['message']}" for r in items)[:3500]
    saved = credentials() if rules.email or rules.telegram else None
    if rules.desktop:
        script = """Add-Type -AssemblyName System.Windows.Forms
        $n=New-Object System.Windows.Forms.NotifyIcon
        $n.Icon=[System.Drawing.SystemIcons]::Information
        $n.Visible=$true
        $n.ShowBalloonTip(7000,'Career Assistant',$env:CAREER_NOTICE,[System.Windows.Forms.ToolTipIcon]::Info)
        Start-Sleep -Seconds 8
        $n.Dispose()"""
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=20,
            check=True,
            env={**os.environ, "CAREER_NOTICE": digest[:240]},
        )
    if rules.telegram:
        telegram(saved.token, "sendMessage", chat_id=saved.chat, text=digest)
    if rules.email:
        message = EmailMessage()
        message["Subject"] = "Карьерный ассистент · новые события"
        message["From"] = saved.user
        message["To"] = saved.recipient
        message.set_content(digest)
        with smtplib.SMTP_SSL(
            saved.smtp, 465, timeout=15, context=ssl.create_default_context()
        ) as server:
            server.login(saved.user, saved.password)
            server.send_message(message)


def tick():
    rules = Rules(**conn.execute("SELECT alerts FROM personal WHERE id=1").fetchone()["alerts"])
    collect(rules)
    items = conn.execute("""UPDATE notices SET delivery='inbox' WHERE id IN
        (SELECT id FROM notices WHERE delivery='pending' ORDER BY id LIMIT 6 FOR UPDATE SKIP LOCKED)
        RETURNING id,message,vacancy_id""").fetchall()
    if items and (rules.desktop or rules.email or rules.telegram):
        result = "sent"
        try:
            deliver(rules, items)
        except Exception as exc:  # noqa: BLE001 - never log provider response or tokens
            result = "failed"
            log.warning("Notification failed: %s", type(exc).__name__)
        conn.execute(
            "UPDATE notices SET delivery=%s WHERE id=ANY(%s)",
            (result, [r["id"] for r in items]),
        )


def worker(stop):
    while not stop.is_set():
        try:
            tick()
        except Exception as exc:  # noqa: BLE001 - keep the timer alive
            log.warning("Notifications: %s", type(exc).__name__)
        stop.wait(60)
