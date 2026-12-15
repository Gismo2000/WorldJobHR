import atexit
from pathlib import Path

from app.db import LIVE_SCHEMA, connect, create_tables

DATA = Path("data")
RESUME_FILE = DATA / "resume.md"
DATA.mkdir(mode=0o700, exist_ok=True)
Path(".runtime").mkdir(mode=0o700, exist_ok=True)
conn = connect()
atexit.register(conn.close)
with conn.transaction():
    create_tables(conn)
    conn.execute(LIVE_SCHEMA)


def resume():
    return RESUME_FILE.read_text(encoding="utf-8").strip() if RESUME_FILE.is_file() else ""


def short_salary(v):
    low, high = v["salary_from"], v["salary_to"]
    if low is None and high is None:
        return "не указана"
    bounds = (
        f"{low:,}–{high:,}"
        if None not in (low, high)
        else (f"от {low:,}" if low is not None else f"до {high:,}")
    )
    return bounds.replace(",", " ") + " " + v["currency"]


def card(v):
    result = {
        k: v[k]
        for k in (
            "id",
            "title",
            "company",
            "format",
            "city",
            "country",
            "url",
            "source",
        )
    }
    return dict(result, salary=short_salary(v), published=str(v["published"] or ""))
