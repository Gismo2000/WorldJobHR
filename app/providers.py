"""Public vacancy feeds. Never send resume text or chat history to a provider."""

import base64
import json
import os
import re
import time
from html import unescape
from urllib.parse import urlparse
from xml.etree import ElementTree

import httpx
from bs4 import BeautifulSoup

# Region, Russian label, English search term, HeadHunter area.
REGIONS = {
    "СНГ и соседи": "KZ Казахстан Kazakhstan 40|RU Россия Russia 113|BY Беларусь Belarus 16|UZ Узбекистан Uzbekistan 97|KG Кыргызстан Kyrgyzstan 48|AM Армения Armenia 13|AZ Азербайджан Azerbaijan 9|TJ Таджикистан Tajikistan 86|TM Туркменистан Turkmenistan 93|MD Молдова Moldova 62|GE Грузия Georgia 28",
    "Европа": "DE Германия Germany 27|PL Польша Poland 74|FR Франция France 101|GB Великобритания United_Kingdom 21|NL Нидерланды Netherlands 65|ES Испания Spain 37|IT Италия Italy 38|CZ Чехия Czechia 199|PT Португалия Portugal 241|AT Австрия Austria 7|CH Швейцария Switzerland 108|LT Литва Lithuania 59|LV Латвия Latvia 57|EE Эстония Estonia 109|FI Финляндия Finland 100|SE Швеция Sweden 149|RS Сербия Serbia 146|UA Украина Ukraine 5",
    "Америка": "US США United_States 85|CA Канада Canada 45|MX Мексика Mexico 2229|BR Бразилия Brazil 243|AR Аргентина Argentina 235",
}
COUNTRIES = {}
for group, entries in REGIONS.items():
    for item in entries.split("|"):
        code, name, english, area = item.split()
        COUNTRIES[code] = {
            "group": group,
            "name": name,
            "english": english.replace("_", " "),
            "area": area,
        }

CITIES = {
    "KZ": "Алматы Астана Караганда Шымкент Павлодар",
    "RU": "Москва Санкт-Петербург Новосибирск Екатеринбург Казань Пермь Томск Краснодар Воронеж Самара Омск Иннополис Уфа Тюмень Владивосток Красноярск Челябинск Ростов-на-Дону",
    "BY": "Минск Гомель",
    "AM": "Ереван",
    "KG": "Бишкек",
    "UZ": "Ташкент",
    "GE": "Тбилиси Батуми",
    "DE": "Берлин Мюнхен Гамбург",
    "PL": "Варшава Краков",
    "RS": "Белград",
    "GB": "Лондон",
    "FR": "Париж",
    "CA": "Торонто",
    "US": "Нью-Йорк",
}


def clean(value):
    return " ".join(BeautifulSoup(unescape(str(value or "")), "html.parser").stripped_strings)[
        :4500
    ]


def job(
    source,
    code,
    url,
    title,
    company,
    city,
    date,
    body="",
    mode="",
    salary=None,
    experience="",
):
    if not url.startswith("https://") or not title or not company:
        raise ValueError("Неполная карточка")
    salary = salary or {}
    currency = (salary.get("currencyCode") or salary.get("currency") or "").upper()
    return {
        "source": source,
        "country": code,
        "url": url.split("?")[0],
        "title": title.strip(),
        "company": company.strip(),
        "city": city or COUNTRIES[code]["name"],
        "published": str(date or "")[:10] or None,
        "text": "\n".join(filter(None, [title, company, city, body]))[:5000],
        "format": mode or "не указан",
        "salary_from": salary.get("from"),
        "salary_to": salary.get("to"),
        "currency": {"RUR": "RUB", "KZT": "KZT"}.get(currency, currency),
        "experience": experience or "",
    }


def arbeitsagentur(client, query):
    base = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service"
    headers = {"X-API-Key": "jobboerse-jobsuche"}
    response = client.get(
        base + "/pc/v6/jobs",
        params={"was": query, "size": 20, "angebotsart": 1},
        headers=headers,
    )
    response.raise_for_status()
    details_available = True
    for vacancy in response.json()["ergebnisliste"]:
        locations = [
            item["adresse"]
            for item in vacancy.get("stellenlokationen", [])
            if (item.get("adresse") or {}).get("land") == "DEUTSCHLAND"
        ]
        ref = vacancy.get("referenznummer") or ""
        title = vacancy.get("stellenangebotsTitel")
        if not locations or not title or not re.fullmatch(r"[a-zA-Z0-9-]+", ref):
            continue
        city = ", ".join(dict.fromkeys(loc["ort"] for loc in locations if loc.get("ort")))
        body = vacancy.get("hauptberuf") or ""
        if details_available:
            encoded = base64.urlsafe_b64encode(ref.encode()).decode()
            try:
                details = client.get(
                    base + "/pc/v4/jobdetails/" + encoded, headers=headers, timeout=4
                )
                if details.is_success:
                    body = clean(details.json().get("stellenangebotsBeschreibung")) or body
                elif details.status_code in {401, 403, 429} or details.status_code >= 500:
                    details_available = False
            except (httpx.RequestError, ValueError):
                details_available = False
        yield job(
            "Bundesagentur für Arbeit",
            "DE",
            "https://www.arbeitsagentur.de/jobsuche/jobdetail/" + ref,
            title,
            vacancy.get("firma") or "Arbeitgeber nicht angegeben",
            city,
            vacancy.get("datumErsteVeroeffentlichung"),
            body,
        )


HH_HOSTS = {
    "KZ": "hh.kz",
    "RU": "hh.ru",
    "BY": "rabota.by",
    "UZ": "hh.uz",
    "KG": "headhunter.kg",
    "TJ": "tajikistan.hh.ru",
}


def hh(client, query, code, known):
    host = HH_HOSTS[code]
    area = COUNTRIES[code]["area"]
    params = {
        "text": query,
        "area": area,
        "order_by": "publication_time",
        "items_on_page": 10,
    }
    if token := os.getenv("HH_TOKEN"):
        params_api = {
            "text": query,
            "area": area,
            "host": host,
            "order_by": "publication_time",
            "per_page": 10,
        }
        r = client.get(
            "https://api.hh.ru/vacancies",
            params=params_api,
            headers={"Authorization": "Bearer " + token},
            follow_redirects=False,
        )
        if r.status_code == 200:
            for v in r.json()["items"]:
                if not v.get("archived"):
                    sn = v.get("snippet") or {}
                    yield job(
                        host,
                        code,
                        f"https://{host}/vacancy/" + str(int(v["id"])),
                        v["name"],
                        v["employer"]["name"],
                        v["area"]["name"],
                        v["published_at"],
                        clean(
                            (sn.get("requirement") or "") + " " + (sn.get("responsibility") or "")
                        ),
                        (v.get("schedule") or {}).get("name"),
                        v.get("salary"),
                        (v.get("experience") or {}).get("name"),
                    )
            return
    page = client.get(f"https://{host}/search/vacancy", params=params).raise_for_status()
    state = BeautifulSoup(page.content, "html.parser", from_encoding="utf-8").select_one(
        "#HH-Lux-InitialState"
    )
    if not state:
        raise ValueError(f"Нет выдачи {host}")
    for v in json.loads(state.text)["vacancySearchResult"]["vacancies"][:10]:
        if v.get("closedForApplicants") or area not in v["area"]["path"].split("."):
            continue
        url = f"https://{host}/vacancy/{int(v['vacancyId'])}"
        title = v["name"]
        employer = v["company"].get("visibleName") or v["company"]["name"]
        city = v["area"]["name"]
        work = str(v.get("workFormats"))
        mode = next(
            (
                name
                for key, name in [
                    ("HYBRID", "гибрид"),
                    ("REMOTE", "удалённо"),
                    ("ON_SITE", "офис"),
                ]
                if key in work
            ),
            "",
        )
        row = job(
            host,
            code,
            url,
            title,
            employer,
            city,
            v["publicationTime"]["$"],
            mode=mode,
            salary=v.get("compensation"),
            experience=v.get("workExperience"),
        )
        if url in known and known[url].startswith(row["text"] + "\n"):
            row["text"] = known[url]
        else:
            time.sleep(0.45)
            detail = client.get(url)
            if detail.status_code in (404, 410):
                continue
            detail.raise_for_status()
            doc = BeautifulSoup(detail.content, "html.parser", from_encoding="utf-8")
            desc = doc.select_one('[data-qa="vacancy-description"]')
            if not desc or doc.select_one('[data-qa="vacancy-archive"]'):
                continue
            row["text"] += "\n" + desc.get_text(" ", strip=True)[:4200]
        yield row


def habr(client, query, codes):
    r = client.get(
        "https://career.habr.com/vacancies",
        params={"q": query, "type": "all", "order": "date"},
    ).raise_for_status()
    state = BeautifulSoup(r.text, "html.parser").select_one('script[type="application/json"]')
    for v in json.loads(state.string)["vacancies"]["list"]:
        if v.get("archived"):
            continue
        places = [x["title"] for x in v.get("locations") or []]
        for code in codes:
            if not set(places).intersection(
                [COUNTRIES[code]["name"], *CITIES.get(code, "").split()]
            ):
                continue
            yield job(
                "Хабр Карьера",
                code,
                "https://career.habr.com/vacancies/" + str(int(v["id"])),
                v["title"],
                v["company"]["title"],
                ", ".join(places),
                v["publishedDate"]["date"],
                ", ".join(x["title"] for x in v.get("skills") or []),
                "удалённо" if v.get("remoteWork") else "",
                v.get("salary"),
            )
            break


def remote(client, query, codes):
    r = client.get(
        "https://jobicy.com/api/v2/remote-jobs", params={"count": 50, "tag": query}
    ).raise_for_status()
    for v in r.json().get("jobs") or []:
        for code in codes:
            names = [
                COUNTRIES[code]["english"],
                {"US": "USA", "GB": "UK"}.get(code, "-"),
            ]
            if not any(x in [g.strip() for g in v["jobGeo"].split(",")] for x in names):
                continue
            if urlparse(v["url"]).hostname == "jobicy.com":
                yield job(
                    "Jobicy",
                    code,
                    v["url"],
                    unescape(v["jobTitle"]),
                    unescape(v["companyName"]),
                    v["jobGeo"],
                    v["pubDate"],
                    clean(v["jobDescription"]),
                    "удалённо",
                )
            break


def web_links(client, query, code):
    """Отдельные результаты веб-поиска не считаются проверенными вакансиями."""
    country = COUNTRIES[code]
    term = f'"{query}" jobs "{country["english"]}"'
    r = client.get(
        "https://www.bing.com/search", params={"q": term, "format": "rss"}
    ).raise_for_status()
    for item in ElementTree.fromstring(r.content).findall("./channel/item"):
        title, url = item.findtext("title", ""), item.findtext("link", "")
        context = (title + " " + url + " " + item.findtext("description", "")).lower()
        if (
            url.startswith("https://")
            and re.search(r"careers?|jobs?|vacanc|ваканси|hiring", context)
            and any(x.lower() in context for x in (country["name"], country["english"]))
            and any(x.lower() in context for x in query.split())
        ):
            yield {"title": title[:150], "url": url}


def employer(client, query, codes, board):
    r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs").raise_for_status()
    for v in r.json()["jobs"]:
        if not all(word.casefold() in v["title"].casefold() for word in query.split()):
            continue
        place = v["location"]["name"]
        for code in codes:
            if COUNTRIES[code]["english"] not in place:
                continue
            url = v["absolute_url"]
            if urlparse(url).hostname in (
                "job-boards.greenhouse.io",
                "boards.greenhouse.io",
                "www.cloudflare.com",
            ):
                yield job(
                    "Greenhouse",
                    code,
                    url,
                    v["title"],
                    v["company_name"],
                    place,
                    v.get("first_published"),
                    mode="удалённо" if "Remote" in place else "",
                )
            break


def web_directories(client, query, code):
    """Поиск страниц с вакансиями. Не импортируем выдачу как отдельные позиции."""
    country = COUNTRIES[code]
    term = f'"{query}" "{country["english"]}" jobs'
    response = client.get("https://search.seznam.cz/", params={"q": term}).raise_for_status()
    doc = BeautifulSoup(response.text, "html.parser")
    geo = [country["english"], country["name"], code]
    if code == "US":
        geo.append("USA")
    if code == "GB":
        geo.append("UK")
    seen = set()
    for a in doc.select('a[href^="https://"]'):
        url = a["href"]
        if url in seen or not a.get_text(strip=True):
            continue
        parsed = urlparse(url)
        if not parsed.hostname or parsed.hostname.endswith("seznam.cz") or parsed.username:
            continue
        seen.add(url)
        title = a.get_text(" ", strip=True)
        text = title + " " + url
        if not re.search(r"careers?|jobs?|vacanc|ваканси|hiring", text, re.IGNORECASE):
            continue
        if not any(w.casefold() in text.casefold() for w in query.split()):
            continue
        if not any(
            re.search(r"(?<!\w)" + re.escape(place) + r"(?!\w)", text, re.IGNORECASE)
            for place in geo
        ):
            continue
        yield {"title": title[:150], "url": url}
