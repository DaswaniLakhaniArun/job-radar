"""TokyoDev and Japan Dev: job boards for English-speaking developers in Japan.

Neither offers an API, so this reads their public pages politely: the list pages give the links to the
offers, and each offer page gives its title (meta tags) and its visible text (requirements, "No Japanese
required", "Apply from abroad"...). It does not depend on the sites' layout, only on their URL shapes."""
from __future__ import annotations

import logging
import re
import time
from typing import Iterable
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .models import Job

log = logging.getLogger(__name__)
TIMEOUT = 30
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; job-radar; personal weekly job search)"}

# Offer URLs on each site
TOKYODEV_JOB = re.compile(r"^/companies/([a-z0-9-]+)/jobs/([a-z0-9-]+)/?$")
JAPANDEV_JOB = re.compile(r"^/jobs/([a-z0-9-]+)/([a-z0-9-]+)/?$")


def job_links(html: str, base: str, pattern: re.Pattern) -> list[str]:
    """Absolute links to offers on a list page, in page order and without repeats."""
    soup = BeautifulSoup(html, "html.parser")
    host = urlparse(base).netloc.removeprefix("www.")
    out: list[str] = []
    for a in soup.find_all("a", href=True):
        url = urljoin(base, a["href"].split("?")[0].split("#")[0])
        parsed = urlparse(url)
        if parsed.netloc.removeprefix("www.") != host or not pattern.match(parsed.path):
            continue
        if url not in out:
            out.append(url)
    return out


def _meta(soup: BeautifulSoup, *names: str) -> str:
    for name in names:
        tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
        if tag and tag.get("content"):
            return tag["content"].strip()
    return ""


_SITE_SUFFIX = re.compile(r"\s*[|\-–—]\s*(TokyoDev|Japan Dev|JapanDev)\s*$", re.I)


def parse_offer(html: str, url: str, source: str, pattern: re.Pattern) -> Job | None:
    """A Job from an offer page, or None if the page has no usable title."""
    soup = BeautifulSoup(html, "html.parser")
    title = _meta(soup, "og:title", "twitter:title") or (soup.title.get_text(strip=True) if soup.title else "")
    title = _SITE_SUFFIX.sub("", title).strip()
    m = pattern.match(urlparse(url).path)
    company_slug = m.group(1) if m else ""
    company = company_slug.replace("-", " ").title()
    # "Platform Engineer at HENNGE" / "HENNGE: Platform Engineer" -> title and company
    at = re.match(r"^(.*?)\s+at\s+(.+)$", title)
    if at:
        title, company = at.group(1).strip(), at.group(2).strip()
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header"]):
        tag.decompose()
    main = soup.find("main") or soup.body or soup
    text = re.sub(r"\n\s*\n+", "\n", main.get_text("\n", strip=True))
    if not title:
        return None
    low = text.lower()
    return Job(
        source=source,
        title=title,
        company=company,
        location="Tokyo, Japan",
        url=url,
        description=text[:15000],
        is_remote=True if re.search(r"fully remote|remote ok|full remote", low) else None,
        search_label=source,
    )


def _board_jobs(name: str, list_urls: list[str], pattern: re.Pattern, keywords: list[str], limit: int,
                errors: list[str]) -> Iterable[Job]:
    session = requests.Session()
    session.headers.update(HEADERS)
    links: list[str] = []
    for list_url in list_urls:
        try:
            resp = session.get(list_url, timeout=TIMEOUT)
            resp.raise_for_status()
        except Exception as exc:
            errors.append(f"{name} · {list_url}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        found = job_links(resp.text, list_url, pattern)
        if not found:
            errors.append(f"{name} · {list_url}: no se encontraron enlaces a ofertas (¿ha cambiado la web?)")
        links.extend(u for u in found if u not in links)
        time.sleep(2)
    # Only open offers whose URL looks like cloud/DevOps work or an entry-level role
    wanted = [u for u in links if any(k in urlparse(u).path.lower() for k in keywords)][:limit]
    log.info("%s: %d links, %d look relevant", name, len(links), len(wanted))
    for url in wanted:
        try:
            resp = session.get(url, timeout=TIMEOUT)
            resp.raise_for_status()
            job = parse_offer(resp.text, url, name, pattern)
        except Exception as exc:
            errors.append(f"{name} · {url}: {type(exc).__name__}")
            continue
        if job:
            log.info("%s: %s · %s", name, job.company, job.title)
            yield job
        time.sleep(2)


def japan_board_jobs(cfg: dict, errors: list[str]) -> Iterable[Job]:
    jc = cfg.get("japan_boards", {})
    if not jc.get("enabled"):
        return
    keywords = [k.lower() for k in jc.get("url_keywords", [])]
    limit = int(jc.get("max_offers_per_site", 40))
    yield from _board_jobs("tokyodev", jc.get("tokyodev", []), TOKYODEV_JOB, keywords, limit, errors)
    yield from _board_jobs("japandev", jc.get("japandev", []), JAPANDEV_JOB, keywords, limit, errors)
