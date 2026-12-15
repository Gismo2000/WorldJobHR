"""Job-board adapters and domain-scoped web discovery."""

import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import quote, urlencode, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from app import providers

CATALOG = json.loads(Path(__file__).with_name("job_sites.json").read_text(encoding="utf-8"))
SEARCH_PAGES = json.loads(Path(__file__).with_name("board_search.json").read_text(encoding="utf-8"))


def hostname(url):
    return (urlsplit(url).hostname or "").removeprefix("www.")


def scoped_url(url, site):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    host = hostname(url)
    domain = hostname(site)
    path = urlsplit(site).path.rstrip("/")
    return (
        bool(domain)
        and (host == domain or host.endswith("." + domain))
        and (not path or parsed.path == path or parsed.path.startswith(path + "/"))
    )


def read_text(node, selector):
    match = node.select_one(selector)
    return match.get_text(" ", strip=True) if match else ""


def stepstone(client, query, code):
    slug = quote("-".join(query.lower().split()), safe="")
    origin = "https://www.stepstone.at/" if code == "AT" else "https://www.stepstone.de/"
    response = client.get(origin + "jobs/" + slug).raise_for_status()
    document = BeautifulSoup(response.text, "html.parser")
    for card in document.select('article[data-testid="job-item"]')[:15]:
        anchor = card.select_one('a[data-at="job-item-title"][href]')
        if not anchor:
            continue
        url = urljoin(origin, anchor["href"])
        if not scoped_url(url, origin):
            continue
        title = anchor.get_text(" ", strip=True)
        company = read_text(card, '[data-at="job-item-company-name"]')
        if title and company:
            yield providers.job(
                "StepStone",
                code,
                url,
                title,
                company,
                read_text(card, '[data-at="job-item-location"]'),
                None,
                read_text(card, '[data-at="job-item-middle"]'),
            )


def linkedin(client, query, code):
    region = providers.COUNTRIES[code]["english"]
    location_query = "Tbilisi, Georgia" if code == "GE" else region
    response = client.get(
        "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search",
        params={"keywords": query, "location": location_query, "start": 0},
    )
    if response.status_code == 404:
        return
    response.raise_for_status()
    for card in BeautifulSoup(response.text, "html.parser").select(".job-search-card")[:15]:
        anchor = card.select_one("a.base-card__full-link[href]")
        title = read_text(card, ".base-search-card__title")
        company = read_text(card, ".base-search-card__subtitle")
        location = read_text(card, ".job-search-card__location")
        if not (
            anchor
            and title
            and company
            and scoped_url(anchor["href"], "https://linkedin.com/jobs/view")
        ):
            continue
        if code != "US" and location.split(",")[-1].strip().casefold() != region.casefold():
            continue
        if code == "US" and not re.search(r"(?:United States|, [A-Z]{2})$", location):
            continue
        date = card.select_one("time[datetime]")
        yield providers.job(
            "LinkedIn",
            code,
            anchor["href"],
            title,
            company,
            location,
            date["datetime"] if date else None,
        )


def indeed(client, query, code):
    origin = next(
        site for site in CATALOG[code] if hostname(site).split(".")[-2:] == ["indeed", "com"]
    )
    response = client.get(origin + "/jobs", params={"q": query}).raise_for_status()
    document = BeautifulSoup(response.text, "html.parser")
    for card in document.select(".job_seen_beacon")[:15]:
        anchor = card.select_one("a.jcs-JobTitle[data-jk]")
        key = anchor.get("data-jk", "") if anchor else ""
        company = read_text(card, '[data-testid="company-name"]')
        title = anchor.get_text(" ", strip=True) if anchor else ""
        if not (re.fullmatch(r"[a-fA-F0-9]{16}", key) and company and title):
            continue
        url = origin + "/viewjob"
        row = providers.job(
            "Indeed",
            code,
            url,
            title,
            company,
            read_text(card, '[data-testid="text-location"]'),
            None,
            read_text(card, '[data-testid="job-snippet"]'),
        )
        row["url"] = url + "?" + urlencode({"jk": key})
        yield row


def xing(client, query, code):
    response = client.get(
        "https://www.xing.com/jobs/search/ki",
        params={"keywords": query, "location": "Deutschland"},
    ).raise_for_status()
    script = BeautifulSoup(response.text, "html.parser").select_one("#runtime-config")
    if not script or not script.string:
        return
    decoder = json.JSONDecoder()
    entries = re.finditer(r'"VisibleJob:[\w.]+"\s*:\s*(?=\{)', script.string)
    for match in list(entries)[:15]:
        item, _ = decoder.raw_decode(script.string, match.end())
        url = item.get("url") or ""
        title = item.get("title")
        company = (item.get("companyInfo") or {}).get("companyNameOverride")
        if not (title and company and scoped_url(url, "https://xing.com/jobs")):
            continue
        location = (item.get("location") or {}).get("city")
        summary = ((item.get("summaryV2") or {}).get("content") or {}).get(
            "keyResponsibilities"
        ) or []
        yield providers.job(
            "XING",
            code,
            url,
            title,
            company,
            location,
            item.get("refreshedAt"),
            "\n".join(summary),
        )


def adapter(code, site):
    domain = hostname(site)
    if code == "KZ" and domain in {"enbek.kz", "qsamruk.kz", "rabota.kz"}:
        return {"enbek.kz": enbek, "qsamruk.kz": qsamruk, "rabota.kz": rabota_kz}[domain]
    if domain == "linkedin.com":
        return linkedin
    if site in CATALOG[code] and (domain == "indeed.com" or domain.endswith(".indeed.com")):
        return indeed
    if code == "AT" and domain == "stepstone.at":
        return stepstone
    if code == "DE":
        return {
            "stepstone.de": stepstone,
            "xing.com": xing,
            "de.indeed.com": indeed,
        }.get(domain)
    return None


def direct_page(query, code, site):
    domain = hostname(site)
    if site not in CATALOG[code] or domain not in SEARCH_PAGES:
        return None
    template = SEARCH_PAGES[domain]
    return "https://" + template.format(
        q=quote(query, safe=""), slug=quote("-".join(query.lower().split()), safe="")
    )


def board_document(client, url, domain):
    # Never follow an external redirect or fetch a user-supplied host.
    for _ in range(4):
        if not scoped_url(url, "https://" + domain) or urlsplit(url).port is not None:
            raise ValueError("Внешнее перенаправление")
        with client.stream("GET", url, follow_redirects=False, timeout=9) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers["location"])
                continue
            response.raise_for_status()
            body = bytearray()
            for block in response.iter_bytes(65536):
                body.extend(block)
                if len(body) > 5_000_000:
                    raise ValueError("Слишком большая страница")
            return BeautifulSoup(bytes(body), "html.parser", from_encoding=response.encoding), url
    raise ValueError("Слишком много перенаправлений")


def posted_on(card, selector):
    match = re.search(r"\b(\d{2})\.(\d{2})\.(\d{4})\b", read_text(card, selector))
    if match:
        day, month, year = match.groups()
        return date(int(year), int(month), int(day))
    return None


def relevant(query, text):
    return all(word.casefold() in text.casefold() for word in query.split())


def enbek(client, query, code):
    origin = "https://www.enbek.kz"
    page = origin + "/ru/search/vacancy?" + urlencode({"prof": query})
    document, _ = board_document(client, page, "enbek.kz")
    for card in document.select(".item-list")[:15]:
        anchor = card.select_one('a[href^="/ru/vacancy/"]')
        title = read_text(card, ".subtitle") or read_text(card, ".title")
        company = read_text(card, ".company-name")
        body = card.get_text(" ", strip=True)
        if not (anchor and title and company and relevant(query, body)):
            continue
        url = urljoin(origin, anchor["href"])
        try:
            doc, _ = board_document(client, url, "enbek.kz")
            detail = structured_vacancy(doc, "enbek.kz", code, url, query)
            if detail:
                body = detail["text"]
        except (httpx.HTTPError, ValueError):
            pass
        yield providers.job(
            "enbek.kz",
            code,
            url,
            title,
            company,
            read_text(card, ".location"),
            posted_on(card, ".right-content"),
            body,
            read_text(card, ".time"),
            experience=read_text(card, ".experience"),
        )


def qsamruk(client, query, code):
    origin = "https://qsamruk.kz"
    document, _ = board_document(
        client, origin + "/vacancy?" + urlencode({"s": query}), "qsamruk.kz"
    )
    for card in document.select('a[href^="/vacancy/"]')[:5]:
        title = read_text(card, ".title")
        company = read_text(card, ".org").split("|")[0].strip()
        if not (title and company and re.fullmatch(r"/vacancy/\d+", card["href"])):
            continue
        url = urljoin(origin, card["href"])
        try:
            detail, _ = board_document(client, url, "qsamruk.kz")
        except (httpx.HTTPError, ValueError):
            continue
        body = read_text(detail, ".vacancy_content .descr")
        if not relevant(query, title + " " + body):
            continue
        fields = card.select(".org .type-work")
        city = fields[-1].get_text(strip=True) if len(fields) >= 2 else ""
        yield providers.job(
            "qsamruk.kz",
            code,
            url,
            title,
            company,
            city,
            posted_on(card, ".date"),
            body,
        )


def rabota_kz(client, query, code):
    origin = "https://rabota.kz"
    document, _ = board_document(
        client, origin + "/job/list?" + urlencode({"q": query}), "rabota.kz"
    )
    for card in document.select('a[href^="/job/list/"]'):
        path = urlsplit(card["href"]).path
        body = card.get_text(" ", strip=True)
        if not re.fullmatch(r"/job/list/[0-9a-f]{24}", path) or not relevant(query, body):
            continue
        title = read_text(card, "._2yjq")
        company = read_text(card, "._3G7V")
        if title and company:
            yield providers.job(
                "rabota.kz",
                code,
                origin + path,
                title,
                company,
                read_text(card, "._1kf7 span").removeprefix("в "),
                None,
                body,
            )


def structured_vacancy(document, domain, code, url, query):
    for script in document.select('script[type="application/ld+json"]'):
        try:
            payload = json.loads(script.string or "")
        except (ValueError, RecursionError):
            continue
        nodes = payload if isinstance(payload, list) else [payload]
        if isinstance(payload, dict) and isinstance(payload.get("@graph"), list):
            nodes = payload["@graph"]
        for node in nodes:
            if not isinstance(node, dict) or node.get("@type") != "JobPosting":
                continue
            company = node.get("hiringOrganization")
            title = node.get("title")
            if not isinstance(company, dict) or not isinstance(company.get("name"), str):
                continue
            if not isinstance(title, str) or not title.strip() or not company["name"].strip():
                continue
            description = providers.clean(node.get("description"))
            if not all(
                word.casefold() in (title + " " + description).casefold() for word in query.split()
            ):
                continue
            location = node.get("jobLocation")
            if isinstance(location, list):
                location = location[0] if location else None
            address = location.get("address") if isinstance(location, dict) else None
            address = address if isinstance(address, dict) else {}
            country = address.get("addressCountry")
            if isinstance(country, str) and len(country) == 2 and country.upper() != code:
                continue
            try:
                posted = date.fromisoformat(str(node.get("datePosted"))[:10])
                if (
                    node.get("validThrough")
                    and date.fromisoformat(str(node["validThrough"])[:10]) < date.today()
                ):
                    continue
            except ValueError:
                continue
            row = providers.job(
                domain,
                code,
                url,
                title,
                company["name"],
                str(address.get("addressLocality") or ""),
                posted,
                description,
            )
            row["url"] = url
            pay = node.get("baseSalary")
            if isinstance(pay, dict) and isinstance(pay.get("value"), dict):
                money = pay["value"]
                for field, key in (
                    ("salary_from", "minValue"),
                    ("salary_to", "maxValue"),
                ):
                    value = money.get(key, money.get("value"))
                    if isinstance(value, (int, float)) and 0 < value < 2_000_000_000:
                        row[field] = round(value)
                row["currency"] = str(pay.get("currency") or "").upper()[:8]
                unit = money.get("unitText")
                if unit:
                    row["text"] += "\nПериод оплаты " + str(unit)[:18]
            if node.get("jobLocationType") == "TELECOMMUTE":
                row["format"] = "удалённо"
            return row
    return None


def board_results(client, query, code, site):
    domain = hostname(site)
    page = direct_page(query, code, site)
    if not page:
        return
    document, base = board_document(client, page, domain)
    yield from extract_results(client, query, code, domain, document, base)


def extract_results(client, query, code, domain, document, base):
    if re.search(
        r"captcha|just a moment|доступ ограничен|access denied",
        read_text(document, "title"),
        re.IGNORECASE,
    ):
        raise ValueError("Проверка доступа")
    seen = set()
    for a in document.select("a[href]"):
        title = a.get_text(" ", strip=True)
        if not title or not all(term.casefold() in title.casefold() for term in query.split()):
            continue
        url = urljoin(base, a["href"]).split("#")[0]
        if url in seen or not scoped_url(url, "https://" + domain):
            continue
        parsed = urlsplit(url)
        if not re.search(
            r"\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}", parsed.path, re.IGNORECASE
        ) and not re.search(
            r"(?:^|&)(?:id|jobid|vacancy_id)=\d{4,}(?:&|$)", parsed.query, re.IGNORECASE
        ):
            continue
        if re.search(
            r"/(?:cv|resume|login|account|register|profile)/",
            parsed.path,
            re.IGNORECASE,
        ):
            continue
        seen.add(url)
        row = None
        if len(seen) <= 3 and parsed.hostname == urlsplit(base).hostname:
            try:
                detail, final = board_document(client, url, domain)
                row = structured_vacancy(detail, domain, code, final, query)
            except (httpx.HTTPError, ValueError, KeyError):
                pass
        yield row or {"url": url, "title": title[:150]}
        if len(seen) >= 8:
            return


def index_terms(query, code, site):
    scope = hostname(site) + urlsplit(site).path.rstrip("/")
    return f'{query} "{providers.COUNTRIES[code]["english"]}" site:{scope}'


def search_page(query, code, site):
    return "https://www.google.com/search?" + urlencode({"q": index_terms(query, code, site)})


def indexed_links(client, query, code, site):
    terms = index_terms(query, code, site)
    response = client.get("https://search.seznam.cz/", params={"q": terms}).raise_for_status()
    document = BeautifulSoup(response.text, "html.parser")
    seen = set()
    for a in document.select('a[href^="https://"]'):
        url = a["href"]
        title = a.get_text(" ", strip=True)
        if not title or url in seen or not scoped_url(url, site):
            continue
        if not any(term.casefold() in (title + " " + url).casefold() for term in query.split()):
            continue
        seen.add(url)
        yield {"title": title[:150], "url": url}
