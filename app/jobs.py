"""Общий импорт для интерфейса, агента и таймера."""

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import date
from functools import lru_cache
from urllib.parse import urlsplit, urlunsplit

import httpx
import numpy as np
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from app import boards, matching, sources
from app import providers as feeds
from app.db import connect
from app.embeddings import embed
from app.store import card, conn, resume

lock = threading.Lock()
sites_wake = threading.Event()
log = logging.getLogger(__name__)
FIELDS = "id,title,company,format,city,country,source,url,published,salary_from,salary_to,currency"


class Filters(BaseModel):
    city: str = Field(default="", max_length=100)
    mode: str = Field(default="", max_length=40)
    currency: str = Field(default="", max_length=10)
    salary: int = Field(default=0, ge=0, le=2000000000)
    days: int = Field(default=0, ge=0, le=365)
    score: int = Field(default=0, ge=0, le=100)
    exclude: str = Field(default="", max_length=300)
    expand: bool = False
    dynamic: bool = False

    def accepts(self, row, fit):
        if self.city.casefold() not in row["city"].casefold():
            return False
        if self.mode and self.mode.casefold() not in row["format"].casefold():
            return False
        if self.currency and self.currency.upper() != row["currency"].upper():
            return False
        if self.salary and (row["salary_to"] or row["salary_from"] or 0) < self.salary:
            return False
        if self.days and (
            not row["published"] or (date.today() - row["published"]).days >= self.days
        ):
            return False
        if self.score and (not fit or fit["score"] < self.score):
            return False
        return not any(
            x.strip() and x.strip().casefold() in (row["company"] + " " + row["title"]).casefold()
            for x in self.exclude.split(",")
        )


class Search(BaseModel):
    profile_id: int | None = None
    filters: Filters = Field(default_factory=Filters)
    query: str = Field(min_length=1, max_length=80)
    extra: str = Field(default="", max_length=80)
    codes: list[str] = Field(min_length=1, max_length=35)
    auto_hours: int = Field(default=6, ge=0, le=168)

    @field_validator("query", "extra")
    @classmethod
    def validate_query(cls, value, info):
        if info.field_name == "extra" and not value.strip():
            return ""
        if not value.strip() or re.search(r"[\r\n@]|https?://", value):
            raise ValueError("Введите профессию или навык")
        return value.strip()

    @field_validator("codes")
    @classmethod
    def validate_codes(cls, value):
        if not set(value) <= feeds.COUNTRIES.keys():
            raise ValueError("Неизвестная страна")
        return list(dict.fromkeys(value))


def settings(profile_id=None):
    row = conn.execute(
        "SELECT id,name,query,codes,auto_hours,checked,report,custom_sites,sites_pending,filters FROM job_settings WHERE id=coalesce(%s,(SELECT selected FROM personal WHERE id=1))",
        (profile_id,),
    ).fetchone()
    if not row:
        raise RuntimeError("Поиск не найден")
    return row


def change_site(code, address, remove=False):
    if code not in boards.CATALOG:
        raise ValueError("Неизвестная страна")
    parsed = urlsplit(address.strip())
    domain = parsed.hostname or ""
    if (
        parsed.scheme not in {"https", "http"}
        or parsed.username
        or parsed.password
        or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*", domain)
        or parsed.port is not None
    ):
        raise ValueError("Укажите публичный адрес сайта")
    url = urlunsplit((parsed.scheme, domain, parsed.path or "/", parsed.query, ""))
    with connect() as db, db.transaction():
        row = db.execute(
            "SELECT id,codes,custom_sites FROM job_settings WHERE id=(SELECT selected FROM personal WHERE id=1) FOR UPDATE"
        ).fetchone()
        custom = row["custom_sites"]
        previous = custom.get(code, [])
        current = (
            [site for site in previous if site != url]
            if remove
            else list(dict.fromkeys([*previous, url]))
        )
        if len(current) > 10:
            raise ValueError("Можно сохранить до 10 сайтов для одной страны")
        if current == previous:
            return custom
        active = code in row["codes"]
        if current:
            custom[code] = current
        else:
            custom.pop(code, None)
        db.execute(
            """UPDATE job_settings SET custom_sites=%s, sites_pending=sites_pending OR %s,
                      ids=CASE WHEN %s THEN '{}' ELSE ids END,retry_after=null WHERE id=%s""",
            (Jsonb(custom), active, active, row["id"]),
        )
    if active:
        sites_wake.set()
    return custom


def source_plan(codes, custom):
    overrides = [(code, site) for code in codes for site in custom.get(code, [])]
    return overrides or [(code, site) for code in codes for site in boards.CATALOG[code]]


def fetch(s, known, source_sites):
    data, status, links = {}, {}, []

    def collect(name, fn, *args):
        count = 0
        references = 0
        try:
            for row in fn(client, s.query, *args):
                if "company" not in row:
                    links.append(row)
                    references += 1
                else:
                    data[row["url"]] = row
                    count += 1
                if references >= 8 or count >= 30:
                    break
            status[name] = count
            if references:
                status[name + " · найдено ссылок"] = references
            return count + references
        except (
            httpx.HTTPError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            feeds.ElementTree.ParseError,
        ) as exc:
            status[name] = f"{count} получено, ошибка " + (
                str(exc.response.status_code)
                if isinstance(exc, httpx.HTTPStatusError)
                else type(exc).__name__
            )
            log.warning("Source %s: %s", name, status[name])
            return count + references

    def search_site(code, site):
        domain = boards.hostname(site)
        name = (
            f"{domain} · {code} · {urlsplit(site).path.rstrip('/')}"
            if sum(c == code and boards.hostname(u) == domain for c, u in source_sites) > 1
            else f"{domain} · {code}"
        )
        found = 0
        if code == "DE" and domain == "arbeitsagentur.de":
            found = collect(name, feeds.arbeitsagentur)
        elif domain == feeds.HH_HOSTS.get(code):
            found = collect(name, feeds.hh, code, known)
        elif adapter := boards.adapter(code, site):
            found = collect(name, adapter, code)
        elif boards.direct_page(s.query, code, site):
            found = collect(name, boards.board_results, code, site)
            if s.filters.dynamic and not found and status.get(name) == 0:
                found = collect(name + " · браузер", sources.rendered, code, site)
        elif site not in boards.CATALOG[code]:
            found = collect(name, sources.custom, code, site)
        if not found:
            collect(name + " · веб-поиск", boards.indexed_links, code, site)

    with (
        httpx.Client(timeout=12, follow_redirects=True) as client,
        ThreadPoolExecutor(10) as pool,
    ):
        tasks = [pool.submit(search_site, code, site) for code, site in source_sites]
        for task in tasks:
            try:
                task.result()
            except Exception as exc:  # noqa: BLE001 - individual site failure
                log.warning("Source failure: %s", type(exc).__name__)
                status["Ошибка источника " + str(tasks.index(task) + 1)] = type(exc).__name__
    return (
        data,
        dict(sorted(status.items())),
        list({row["url"]: row for row in links}.values()),
    )


def refresh(s, save=False):
    if not lock.acquire(False):
        raise RuntimeError("Уже идёт обновление вакансий")
    try:
        profile = settings(s.profile_id)
        custom_sites = profile["custom_sites"]
        source_sites = source_plan(s.codes, custom_sites)
        known = {
            r["url"]: r["text"]
            for r in conn.execute(
                "SELECT url,text FROM active_jobs WHERE country=ANY(%s) AND coalesce(indexed_at,seen)>now()-interval '24 hours'",
                (s.codes,),
            )
        }
        data, status, links = fetch(s, known, source_sites)
        if s.extra and s.extra.casefold() != s.query.casefold():
            other, second, more = fetch(
                s.model_copy(update={"query": s.extra, "extra": ""}),
                {**known, **{u: v["text"] for u, v in data.items()}},
                source_sites,
            )
            data.update(other)
            status.update({name + " · " + s.extra: count for name, count in second.items()})
            links.extend(more)
        translations = {}
        if s.filters.expand:
            for code in s.codes:
                sites = [site for site in source_sites if site[0] == code]
                if not sites:
                    continue
                try:
                    translations[code] = sources.variants(s.query, code)
                except Exception as exc:  # noqa: BLE001 - keep literal results
                    status["Перевод · " + code] = type(exc).__name__
                    continue
                for term in translations[code]:
                    extra, stats, refs = fetch(
                        s.model_copy(update={"query": term, "extra": ""}), known, sites
                    )
                    data.update(extra)
                    links.extend(refs)
                    status.update({name + " · " + term: n for name, n in stats.items()})
        before = len(data)
        data = sources.unique(data)
        fresh = [v for url, v in data.items() if known.get(url) != v["text"]]
        for offset in range(0, len(fresh), 8):
            batch = fresh[offset : offset + 8]
            vectors = embed([v["text"][:3000] for v in batch])
            for v, vec in zip(batch, vectors, strict=True):
                v["embedding"] = np.array(vec)
        ids = []
        with connect() as db, db.transaction():
            for v in data.values():
                if "embedding" not in v:
                    v["embedding"] = None
                row = db.execute(
                    """
                  INSERT INTO vacancies(title,company,city,format,salary_from,salary_to,currency,experience,
                      text,embedding,source,url,country,published,seen,indexed_at)
                  VALUES (%(title)s,%(company)s,%(city)s,%(format)s,%(salary_from)s,%(salary_to)s,%(currency)s,
                      %(experience)s,%(text)s,%(embedding)s,%(source)s,%(url)s,%(country)s,%(published)s,now(),now())
                  ON CONFLICT(url) DO UPDATE SET title=excluded.title, company=excluded.company, city=excluded.city,
                      format=excluded.format,salary_from=excluded.salary_from,salary_to=excluded.salary_to,
                      currency=excluded.currency,experience=excluded.experience,text=excluded.text,
                      embedding=coalesce(excluded.embedding,vacancies.embedding),published=excluded.published,
                      indexed_at=CASE WHEN excluded.embedding IS NULL THEN coalesce(vacancies.indexed_at,vacancies.seen) ELSE now() END,
                      country=excluded.country,source=excluded.source,seen=now() RETURNING id""",
                    v,
                ).fetchone()
                ids.append(row["id"])
            report = {
                "count": len(ids),
                "sources": status,
                "links": links,
                "extra": s.extra,
                "duplicates": before - len(data),
                "translations": translations,
            }
            if save:
                pid = profile["id"]
                if not ids and any(isinstance(v, str) for v in status.values()):
                    report["warning"] = (
                        "Источники не вернули карточки. Сохранена предыдущая подборка."
                    )
                    db.execute(
                        """UPDATE job_settings SET checked=now(),sites_pending=false,
                        report=coalesce(report,'{}') || %s WHERE id=%s AND custom_sites=%s""",
                        (
                            Jsonb({k: report[k] for k in ("warning", "sources", "links")}),
                            pid,
                            Jsonb(custom_sites),
                        ),
                    )
                else:
                    db.execute(
                        """UPDATE job_settings SET query=%s,codes=%s,auto_hours=%s,checked=now(),report=%s,
                        ids=%s,sites_pending=false,filters=%s,retry_after=null WHERE id=%s AND custom_sites=%s""",
                        (
                            s.query,
                            s.codes,
                            s.auto_hours,
                            Jsonb(report),
                            ids,
                            Jsonb(s.filters.model_dump()),
                            pid,
                            Jsonb(custom_sites),
                        ),
                    )
                db.execute(
                    "INSERT INTO search_runs(profile_id,report) values (%s,%s)",
                    (pid, Jsonb(report)),
                )
        with matching.mutex:
            for v, job_id in zip(data.values(), ids, strict=True):
                if v["embedding"] is not None:
                    matching.scores.pop(job_id, None)
        if save and resume():
            matching.wake.set()
        return ids, report
    finally:
        lock.release()


@lru_cache(maxsize=1)
def resume_vector(text):
    return np.array(embed([text])[0])


def listings(ids=None, limit=500, favorites=False, filters=None):
    filters = filters or (
        Filters(**settings()["filters"]) if ids is None and not favorites else Filters()
    )
    text = resume()
    sql = (
        "SELECT " + FIELDS + ", EXISTS(SELECT FROM favorites f WHERE f.vacancy_id=v.id) AS favorite"
    )
    params = []
    if text:
        try:
            params.append(resume_vector(text[:5000]))
            sql += ", 1-(embedding <=> %s) AS similarity"
        except (httpx.HTTPError, ConnectionError, KeyError, ValueError):
            log.warning("Не удалось получить вектор резюме. Использую сохранённые оценки.")
    sql += (
        " FROM vacancies v WHERE v.id IN (SELECT vacancy_id FROM favorites)"
        if favorites
        else " FROM selected_jobs v"
        if ids is None
        else " FROM active_jobs v WHERE id=ANY(%s)"
    )
    use_similarity = bool(params)
    if ids is not None:
        params.append(ids)
    sql += (
        " ORDER BY "
        + ("similarity DESC NULLS LAST," if use_similarity else "")
        + "published DESC NULLS LAST,id LIMIT %s"
    )
    rows = conn.execute(sql, (*params, 10000 if ids is None else limit)).fetchall()
    output = [
        dict(
            card(r),
            favorite=r["favorite"],
            fit=matching.scores.get(r["id"]) if text else None,
            similarity=round(r["similarity"], 3) if r.get("similarity") is not None else None,
        )
        for r in rows
        if filters.accepts(r, matching.scores.get(r["id"]))
    ]

    output.sort(key=lambda v: v["fit"]["score"] if v["fit"] else -1, reverse=True)
    return output[:limit]


def online(query, countries=None):
    profile = settings()
    filters = Filters(**profile["filters"])
    s = Search(
        profile_id=profile["id"],
        query=query,
        codes=countries or profile["codes"],
        filters=filters,
    )
    ids, report = refresh(s)
    # Newly fetched jobs do not have a score until the saved search is evaluated.
    ranked = listings(ids, min(len(ids), 500), filters=filters.model_copy(update={"score": 0}))
    by_source = {}
    for row in ranked:
        by_source.setdefault(row["source"], []).append(row)
    diverse = [rows[0] for rows in by_source.values()]
    included = {row["id"] for row in diverse}
    return {
        "jobs": (diverse + [row for row in ranked if row["id"] not in included])[:8],
        "sources": report["sources"],
        "count": len(ids),
        "web_links": report["links"][:10],
        "translations": report["translations"],
        "score_pending": bool(filters.score),
    }


API_MARKER = 7623701
SCHEDULE_LOCK = 7623702


def update_if_due():
    with connect() as db:
        if not db.execute(
            "SELECT pg_try_advisory_lock(%s) AS acquired", (SCHEDULE_LOCK,)
        ).fetchone()["acquired"]:
            return False
        return _scheduled()


def _scheduled():
    if lock.locked():
        return False
    rows = conn.execute("""SELECT id AS profile_id,query,codes,auto_hours,filters,coalesce(report->>'extra','') AS extra FROM job_settings
        WHERE (retry_after IS NULL OR retry_after<=now()) AND
        (sites_pending OR (auto_hours>0 AND (checked IS NULL OR checked+auto_hours*interval '1 hour'<=now())))
        ORDER BY checked NULLS FIRST""").fetchall()
    for row in rows:
        try:
            refresh(Search(**row), save=True)
        except Exception as exc:  # noqa: BLE001 - independent schedules
            conn.execute(
                "UPDATE job_settings SET retry_after=now()+interval '10 minutes' WHERE id=%s",
                (row["profile_id"],),
            )
            log.warning("Profile update: %s", type(exc).__name__)
    return bool(rows)


@asynccontextmanager
async def lifespan(app):
    conn.execute("SELECT pg_advisory_lock_shared(%s)", (API_MARKER,))
    conn.execute(
        "UPDATE chat_turns SET running=false, error='Ответ прерван перезапуском сервера.' WHERE running"
    )
    from app import alerts

    stop = threading.Event()
    threading.Thread(target=alerts.worker, args=(stop,), daemon=True, name="alerts").start()

    def worker():
        while not stop.is_set():
            try:
                update_if_due()
            except Exception:
                log.exception("Не удалось обновить вакансии")
                stop.wait(240)
            sites_wake.wait(60)
            sites_wake.clear()

    threading.Thread(target=worker, daemon=True, name="vacancies").start()
    threading.Thread(target=matching.worker, args=(stop,), daemon=True, name="resume-fit").start()
    matching.wake.set()
    try:
        yield
    finally:
        stop.set()
        sites_wake.set()
        matching.wake.set()
        conn.execute("SELECT pg_advisory_unlock_shared(%s)", (API_MARKER,))
