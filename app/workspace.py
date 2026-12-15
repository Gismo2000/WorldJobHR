"""Personal workspace API."""

from collections import Counter
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app import alerts, chats, engines, jobs, matching, model_api, studio
from app.db import connect
from app.store import conn

router = APIRouter(prefix="/api")


def provider(request):
    from app.main import check_limits, current_model

    profile = current_model(request)
    check_limits(request.client.host, profile)
    return profile


class Memory(BaseModel):
    model_config = ConfigDict(str_max_length=1200, str_strip_whitespace=True)
    cities: str = ""
    languages: str = ""
    mode: str = ""
    salary: int = Field(default=0, ge=0, le=2000000000)
    currency: str = ""
    relocation: str = ""
    excluded: str = ""
    goals: str = ""
    notes: str = ""
    cloud: bool = False


@router.get("/memory")
def memory():
    return conn.execute("SELECT memory FROM personal WHERE id=1").fetchone()["memory"]


@router.put("/memory")
def set_memory(req: Memory):
    data = req.model_dump(exclude_defaults=True)
    conn.execute("UPDATE personal SET memory=%s WHERE id=1", (Jsonb(data),))
    matching.invalidate()
    return data


class NamedSearch(jobs.Search):
    name: str = Field(min_length=1, max_length=64)


@router.get("/profiles")
def profiles():
    return conn.execute(
        "SELECT id,name,codes,query,auto_hours,checked,filters,cardinality(ids) AS total FROM job_settings ORDER BY id"
    ).fetchall()


@router.post("/profiles")
def create_profile(req: NamedSearch):
    with connect() as db, db.transaction():
        key = db.execute(
            """INSERT INTO job_settings(name,query,codes,auto_hours,filters,report)
            VALUES(%s,%s,%s,%s,%s,%s) RETURNING id""",
            (
                req.name,
                req.query,
                req.codes,
                req.auto_hours,
                Jsonb(req.filters.model_dump()),
                Jsonb({"extra": req.extra}),
            ),
        ).fetchone()["id"]
        db.execute("UPDATE personal SET selected=%s WHERE id=1", (key,))
    return jobs.settings(key)


@router.put("/profiles/{key}")
def select_profile(key: int):
    if not conn.execute(
        "UPDATE personal SET selected=%s WHERE id=1 AND EXISTS(SELECT FROM job_settings WHERE id=%s)",
        (key, key),
    ).rowcount:
        raise HTTPException(404, "Поиск не найден")
    return jobs.settings(key)


@router.delete("/profiles/{key}")
def remove_profile(key: int):
    if key == 1 or jobs.lock.locked():
        raise HTTPException(409, "Основной или обновляемый поиск нельзя удалить.")
    with connect() as db, db.transaction():
        db.execute("UPDATE personal SET selected=1 WHERE selected=%s", (key,))
        db.execute("DELETE FROM job_settings WHERE id=%s", (key,))
    return jobs.settings()


@router.get("/favorites")
def favorites():
    return jobs.listings(favorites=True)


@router.put("/favorites/{key}")
def favorite(key: int, enabled: bool):
    studio.job(key)
    conn.execute(
        "INSERT INTO favorites(vacancy_id) VALUES(%s) ON CONFLICT DO NOTHING"
        if enabled
        else "DELETE FROM favorites WHERE vacancy_id=%s",
        (key,),
    )
    return {"ok": True}


class Stage(BaseModel):
    status: Literal["saved", "sent", "interview", "offer", "rejected"]
    contact: str = Field(default="", max_length=300)
    note: str = Field(default="", max_length=3000)
    interview_at: datetime | None = None
    applied_at: datetime | None = None
    remind_at: datetime | None = None
    cv_id: int | None = None
    letter_id: int | None = None


@router.patch("/applications/{key}")
def stage(key: int, req: Stage):
    with connect() as db, db.transaction():
        row = db.execute("SELECT * FROM applications WHERE id=%s FOR UPDATE", (key,)).fetchone()
        if not row:
            raise HTTPException(404, "Отклик не найден")
        for field in ("cv_id", "letter_id"):
            value = getattr(req, field)
            if value and studio.material(value)["kind"] != field.split("_")[0]:
                raise HTTPException(422, "Проверьте тип документа")
        data = {**row, **req.model_dump(exclude_unset=True)}
        if row["status"] != req.status:
            db.execute(
                "INSERT INTO application_history(application_id,stage) VALUES(%s,%s)",
                (key, req.status),
            )
        result = db.execute(
            """UPDATE applications SET status=%(status)s,note=%(note)s,contact=%(contact)s,interview_at=%(interview_at)s,
            applied_at=coalesce(%(applied_at)s,CASE WHEN %(status)s='sent' THEN now() END),
            remind_at=%(remind_at)s,cv_id=%(cv_id)s,letter_id=%(letter_id)s WHERE id=%(id)s RETURNING *""",
            data,
        ).fetchone()
    return result


@router.get("/materials")
def materials():
    return conn.execute(
        "SELECT id,kind,title,vacancy_id,language,created_at FROM materials ORDER BY id DESC"
    ).fetchall()


@router.post("/materials/draft")
def draft(req: studio.Draft, request: Request):
    return studio.draft(req, provider(request))


@router.post("/materials")
def save_document(req: studio.Version):
    return studio.save(req)


@router.get("/materials/{key}")
def document(key: int):
    return studio.material(key)


@router.delete("/materials/{key}")
def delete_document(key: int):
    conn.execute("DELETE FROM materials WHERE id=%s", (key,))
    return {"ok": True}


@router.get("/materials/{key}/{fmt}")
def download(key: int, fmt: str):
    return studio.export(key, fmt)


@router.post("/interviews")
def practice(req: studio.Practice, request: Request):
    return studio.practice(req, provider(request))


@router.get("/interviews")
def interviews():
    return conn.execute(
        "SELECT i.*,v.title,v.company FROM interviews i JOIN vacancies v ON v.id=i.vacancy_id ORDER BY i.id DESC LIMIT 100"
    ).fetchall()


@router.get("/dashboard")
def dashboard():
    rows = conn.execute("SELECT id,text FROM profile_jobs").fetchall()
    counts = Counter(r["status"] for r in conn.execute("SELECT status FROM applications"))
    skills = Counter()
    for r in rows:
        for name in [
            "Python",
            "Java",
            "JavaScript",
            "TypeScript",
            "AWS",
            "Docker",
            "SQL",
            "Linux",
            "Git",
            "React",
            "Kubernetes",
            "FastAPI",
            "Django",
            "Excel",
            "Go",
            "C++",
            "SAP",
            "PostgreSQL",
            "Figma",
        ]:
            if matching.mentions(name.lower(), r["text"].lower()):
                skills[name] += 1
    return {
        "total": len(rows),
        "strong": sum(matching.scores.get(r["id"], {}).get("score", 0) >= 80 for r in rows),
        "today": conn.execute(
            "SELECT count(*) n FROM profile_jobs WHERE first_seen>=current_date"
        ).fetchone()["n"],
        "stages": dict(counts),
        "skills": skills.most_common(10),
        "sources": conn.execute(
            "SELECT source,count(*) n FROM profile_jobs GROUP BY source ORDER BY n DESC"
        ).fetchall(),
        "days": conn.execute(
            "SELECT first_seen::date AS day,count(*) n FROM profile_jobs WHERE first_seen>=current_date-13 GROUP BY day ORDER BY day"
        ).fetchall(),
        "salaries": conn.execute("""SELECT country,currency,count(*) n,round(avg(coalesce((salary_from::numeric+salary_to)/2,salary_from,salary_to))) amount
            FROM profile_jobs WHERE currency<>'' AND coalesce(salary_from,salary_to)>0 AND text NOT LIKE '%%Период оплаты%%' GROUP BY country,currency""").fetchall(),
        "usage": conn.execute("""SELECT model,count(*) n,sum(input_tokens+output_tokens) tokens,sum(cost_usd) cost,bool_and(priced) priced
            FROM traces WHERE created_at>=current_date GROUP BY model""").fetchall(),
        "funnel": conn.execute("""SELECT count(*) FILTER(WHERE applied_at IS NOT NULL OR status IN ('sent','interview','offer') OR EXISTS(SELECT FROM application_history h WHERE h.application_id=a.id AND stage='interview')) AS sent,
              count(*) FILTER(WHERE status IN ('interview','offer') OR EXISTS(SELECT FROM application_history h WHERE h.application_id=a.id AND stage='interview')) AS interviews FROM applications a""").fetchone(),
        "runs": conn.execute(
            """SELECT s.name,r.created_at,r.report FROM search_runs r JOIN job_settings s ON r.profile_id=s.id ORDER BY r.id DESC LIMIT 8"""
        ).fetchall(),
    }


@router.get("/inbox")
def inbox():
    return {
        "rules": conn.execute("SELECT alerts FROM personal WHERE id=1").fetchone()["alerts"],
        "configured": alerts.FILE.exists(),
        "max_score": max((fit["score"] for fit in matching.scores.copy().values()), default=None),
        "items": conn.execute(
            "SELECT n.*,v.url FROM notices n LEFT JOIN vacancies v ON v.id=n.vacancy_id ORDER BY n.id DESC LIMIT 100"
        ).fetchall(),
    }


@router.post("/inbox/read")
def read():
    conn.execute("UPDATE notices SET opened=true WHERE NOT opened")
    return {"ok": True}


def check_inbox_request(request):
    version = request.headers.get("x-model-revision")
    if not version or request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise HTTPException(403, "Обновите страницу")
    model_api.active(version)


@router.post("/inbox/telegram")
def setup_telegram(req: dict, request: Request):
    check_inbox_request(request)
    try:
        login = alerts.Credentials.model_validate(req)
        return alerts.telegram_setup(login, req.get("code", ""))
    except alerts.SetupError as exc:
        raise HTTPException(422, str(exc)) from None
    except (OSError, ValueError, TypeError):
        raise HTTPException(422, "Проверьте параметры Telegram.") from None


@router.put("/inbox")
def configure(req: dict, request: Request):
    check_inbox_request(request)
    try:
        login = alerts.Credentials.model_validate(req["login"]) if req.get("login") else None
        rules = alerts.Rules.model_validate(req.get("rules", {}))
        alerts.configure(rules, login)
        if req.get("clear") and not rules.email and not rules.telegram:
            alerts.FILE.unlink(missing_ok=True)
    except alerts.SetupError as exc:
        raise HTTPException(422, str(exc)) from None
    except (OSError, ValueError, TypeError):
        raise HTTPException(
            422, "Проверьте порог от 0 до 100, час от 0 до 23 и настройки каналов."
        ) from None
    return inbox()


class Routing(BaseModel):
    scoring: str = ""
    writing: str = ""
    keywords: str = ""
    interview: str = ""
    vision: str = ""
    rates: dict[str, tuple[float, float]] = Field(default_factory=dict)


@router.get("/engines")
def engines_status():
    return {
        **engines.equipment(),
        "routing": conn.execute("SELECT routing FROM personal WHERE id=1").fetchone()["routing"],
    }


@router.put("/engines")
def configure_engines(req: Routing):
    info = engines.equipment()
    for role, model in req.model_dump(exclude={"rates"}).items():
        if role == "writing" and model == "colibri-35b" and info["large"]:
            continue
        if role == "keywords" and model == "lab-0.8b" and info["small"]:
            continue
        if model and model not in info["models"]:
            raise HTTPException(422, "Модель недоступна")
    if any(not 0 <= rate <= 100000 for pair in req.rates.values() for rate in pair):
        raise HTTPException(422, "Проверьте тариф")
    conn.execute("UPDATE personal SET routing=%s WHERE id=1", (Jsonb(req.model_dump()),))
    matching.invalidate()
    return {"ok": True}


@router.post("/chats/{key}/stop")
def stop(key: UUID, turn: int | None = None):
    row = conn.execute("SELECT id FROM chat_turns WHERE chat_id=%s AND running", (key,)).fetchone()
    if row and (turn is None or turn == row["id"]):
        chats.cancelled.add(row["id"])
    return {"ok": True}
