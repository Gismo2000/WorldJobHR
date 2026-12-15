"""Application services. Only READ_TOOLS are registered with the chat model."""

import json

import httpx
import numpy as np
from pydantic import validate_call

from app import jobs, rag
from app.embeddings import embed
from app.store import card, conn, resume


def search_online(query: str, countries: list[str] | None = None):
    """Ищи в интернете по профессии или технологии из вопроса. Коды стран передавай только если они указаны явно."""
    return jobs.online(query, countries)


def search_vacancies(query: str, limit: int = 5):
    """Ранжируй вакансии активного поиска по близости к запросу."""
    size = max(1, min(10, limit))
    try:
        vector = np.asarray(embed([query[:1500]])[0])
        records = conn.execute(
            f"SELECT {jobs.FIELDS} FROM selected_jobs ORDER BY embedding <=> %s NULLS LAST, published DESC LIMIT %s",
            (vector, size),
        )
    except (httpx.HTTPError, ValueError):
        return filter_vacancies(keyword=query)[:size]
    return [card(r) for r in records]


def filter_vacancies(keyword: str = "", currency: str = "", min_salary: int = 0, format: str = ""):
    """Ищи по точным условиям внутри активной подборки. Зарплата проверяется по верхней границе."""
    return [
        card(r)
        for r in conn.execute(
            f"""SELECT {jobs.FIELDS} FROM selected_jobs
        WHERE strpos(lower(title||' '||text),lower(%(keyword)s))>0
        AND (%(currency)s='' OR currency=upper(%(currency)s))
        AND (%(mode)s='' OR format=%(mode)s)
        AND coalesce(salary_to,salary_from,0)>=%(pay)s
        ORDER BY published DESC NULLS LAST, id LIMIT 30""",
            dict(keyword=keyword, currency=currency, mode=format, pay=min_salary),
        )
    ]


def vacancy_record(vacancy_id: int):
    return conn.execute(
        f"SELECT {jobs.FIELDS},experience,text FROM accessible_jobs WHERE id=%s", (vacancy_id,)
    ).fetchone()


def get_vacancy(vacancy_id: int):
    """Прочитай сохранённый текст вакансии по номеру."""
    return json.dumps(vacancy_record(vacancy_id), ensure_ascii=False, default=str)


def get_resume():
    """Получить резюме для анализа по запросу кандидата."""
    return resume() or "Нет сохранённого резюме"


def search_notes(query: str):
    """Найди релевантные записи в локальных заметках о собеседованиях."""
    return rag.search_notes(query)


def list_applications():
    """Покажи этапы и заметки последних 50 откликов."""
    return conn.execute(
        "SELECT id,vacancy_id,position,company,note,status FROM applications ORDER BY created_at DESC LIMIT 50"
    ).fetchall()


def add_application(vacancy_id: int, note: str = ""):
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(1101,%s::int)", (vacancy_id,))
        found = conn.execute(
            "SELECT id FROM applications WHERE vacancy_id=%s ORDER BY id LIMIT 1", (vacancy_id,)
        ).fetchone()
        if found:
            return {"existing": found["id"]}
        row = conn.execute(
            """INSERT INTO applications(position,company,status,note,vacancy_id)
            SELECT title,coalesce(nullif(company,''),'Без названия'),'saved',%s,id FROM accessible_jobs
            WHERE id=%s RETURNING id,vacancy_id,position,company,status""",
            (note, vacancy_id),
        ).fetchone()
        if not row:
            raise ValueError(f"Вакансия #{vacancy_id} недоступна")
        return {"added": row}


READ_TOOLS = (
    get_vacancy,
    get_resume,
    list_applications,
    filter_vacancies,
    search_notes,
    search_online,
    search_vacancies,
)
HANDLERS = {f.__name__: validate_call(f) for f in (*READ_TOOLS, add_application)}


def run_tool(name, args):
    result = HANDLERS[name](**args)
    if isinstance(result, str):
        return result
    return json.dumps(result, ensure_ascii=False, default=str)
