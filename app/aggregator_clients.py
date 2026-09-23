import re
import time
import urllib.parse
from html import unescape

import httpx

from app import filters


USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
TIMEOUT = 20.0
FULL_JD_TIMEOUT = 10.0

DISCOVERED_COMPANIES: list[dict] = []

_GREENHOUSE_URL_RE = re.compile(r"(?:job-boards|boards)\.greenhouse\.io/([^/]+)/jobs/(\d+)")
_LEVER_URL_RE = re.compile(r"jobs\.lever\.co/([^/]+)/([0-9a-f-]{36})")
_SCRIPT_STYLE_RE = re.compile(r"(?is)<(script|style)[^>]*>.*?</\1>")


def _collapse_whitespace(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines()]
    out: list[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return "\n".join(out).strip()


def _html_page_to_text(html_content: str) -> str:
    if not html_content:
        return ""
    text = html_content
    # Remove script and style elements
    text = _SCRIPT_STYLE_RE.sub(" ", text)
    # Block endings and line breaks to newlines
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p>", "\n\n", text)
    text = re.sub(r"(?i)</li>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "\n• ", text)
    text = re.sub(r"(?i)</?(?:h[1-6]|div|section|article|header|footer|tr|table|ul|ol)[^>]*>", "\n", text)
    # Remove any remaining tags
    text = re.sub(r"<[^>]+>", "", text)
    # Decode HTML entities
    text = unescape(text)
    # Clean up whitespace while preserving meaningful newlines
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    collapsed: list[str] = []
    for line in lines:
        if line or (collapsed and collapsed[-1]):
            collapsed.append(line)
    return "\n".join(collapsed).strip()


def fetch_via_browser(url: str, timeout_ms: int = 20000) -> str | None:
    """Headless browser rendering for single pages / full JD text."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None

    headers = {"Accept-Language": "en-US,en;q=0.9"}
    if "indeed.com" in url:
        headers["Referer"] = "https://ph.indeed.com/jobs?q=software+developer&l=Philippines"
    elif "jobstreet.com" in url:
        headers["Referer"] = "https://ph.jobstreet.com/jobs"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(
                    user_agent=USER_AGENT,
                    extra_http_headers=headers
                )
                page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
                page.wait_for_timeout(1500)

                selectors = [
                    '#jobDescriptionText',
                    '.jobsearch-JobComponent-description',
                    '#jobsearch-ViewjobPaneWrapper',
                    '[data-automation="jobAdDetails"]',
                    '[data-automation="jobDescription"]',
                    '[data-automation="mobileTemplate"]',
                    'div[data-automation="job-details-page"]',
                    'main',
                    'article',
                    'body'
                ]
                body_text = ""
                for sel in selectors:
                    el = page.locator(sel).first
                    if el.count() > 0:
                        t = el.inner_text().strip()
                        if len(t) > 100:
                            body_text = t
                            break
                if not body_text:
                    body_text = page.inner_text("body")
            finally:
                browser.close()
    except Exception:
        return None

    return _collapse_whitespace(body_text) or None


_LINKEDIN_JOB_ID_RE = re.compile(r"linkedin\.com/jobs/view/(?:[a-zA-Z0-9-]+-)?(\d+)")


def fetch_full_description(redirect_url: str) -> dict:
    empty = {"description": None, "ats": None, "slug": None}
    if not redirect_url:
        return empty

    # Fast path for LinkedIn: use the clean guest jobPosting endpoint to get pure English JD
    m_li = _LINKEDIN_JOB_ID_RE.search(redirect_url)
    if m_li:
        job_id = m_li.group(1)
        try:
            resp = httpx.get(
                f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}",
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept-Language": "en-US,en;q=0.9",
                },
                timeout=FULL_JD_TIMEOUT,
            )
            if resp.status_code == 200:
                desc_m = re.search(r'<div class="show-more-less-html__markup[^"]*">([\s\S]*?)</div>', resp.text)
                if desc_m:
                    return {"description": _html_page_to_text(desc_m.group(1)), "ats": None, "slug": None}
        except Exception:
            pass

    # Fast path for JobStreet & Indeed: use headless browser to bypass Cloudflare/bot checks and get rich JD
    if "jobstreet.com" in redirect_url or "indeed.com" in redirect_url:
        browser_text = fetch_via_browser(redirect_url)
        return {"description": browser_text, "ats": None, "slug": None}

    resp = None
    try:
        resp = httpx.get(
            redirect_url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=FULL_JD_TIMEOUT,
            follow_redirects=True,
        )
        resp.raise_for_status()
    except Exception:
        resp = None

    if resp is not None:
        final_url = str(resp.url)

        m = _GREENHOUSE_URL_RE.search(final_url)
        if m:
            slug, job_id = m.groups()
            try:
                job_resp = httpx.get(
                    f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}",
                    params={"content": "true"},
                    headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
                    timeout=FULL_JD_TIMEOUT,
                )
                job_resp.raise_for_status()
                content = job_resp.json().get("content")
                if content:
                    return {"description": content, "ats": "greenhouse", "slug": slug}
            except Exception:
                pass

        m = _LEVER_URL_RE.search(final_url)
        if m:
            slug, posting_id = m.groups()
            try:
                job_resp = httpx.get(
                    f"https://api.lever.co/v0/postings/{slug}/{posting_id}",
                    params={"mode": "json"},
                    headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
                    timeout=FULL_JD_TIMEOUT,
                )
                job_resp.raise_for_status()
                data = job_resp.json()
                content = data.get("descriptionPlain") or data.get("description")
                if content:
                    return {"description": content, "ats": "lever", "slug": slug}
            except Exception:
                pass

        text = _html_page_to_text(resp.text)
        if text:
            return {"description": text, "ats": None, "slug": None}

    browser_text = fetch_via_browser(redirect_url)
    return {"description": browser_text, "ats": None, "slug": None}



def fetch_jobstreet(params: dict) -> list[dict]:
    """Fetch jobs from JobStreet Philippines via Playwright browser scraping.
    JobStreet protects endpoints with Cloudflare, so headless browser rendering
    is required to execute the client-side React app and extract real job cards.

    Accepted params (all optional):
        what             - keyword query string (e.g. "React developer")
        where            - location string (e.g. "Philippines", "Metro Manila")
        max_pages        - number of pages to fetch (default 1)
    """
    params = dict(params)
    what = params.get("what", "")
    where = params.get("where", "Philippines")
    max_pages = params.get("max_pages", 1)

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[WARN] JobStreet PH requires Playwright (pip install playwright && playwright install chromium). Skipping.", flush=True)
        return []

    jobs: list[dict] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(user_agent=USER_AGENT)
            for page_num in range(1, max_pages + 1):
                query_params = {"keywords": what, "where": where}
                if page_num > 1:
                    query_params["page"] = page_num
                url = f"https://ph.jobstreet.com/jobs?{urllib.parse.urlencode(query_params)}"
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=20000)
                    page.wait_for_timeout(2500)
                except Exception as exc:
                    print(f"[WARN] JobStreet PH page {page_num} navigation error: {exc}", flush=True)
                    break

                articles = page.locator("article").all()
                if not articles:
                    break

                for art in articles:
                    t_el = art.locator('h3, [data-automation="jobTitle"]').first
                    title = (t_el.text_content() or "").strip() if t_el.count() > 0 else ""
                    if not title:
                        continue

                    href = ""
                    for sel in ['a[data-automation="jobTitle"]', 'a[data-automation="job-card-title"]', 'a[href*="/job/"]', 'h3 a', 'a']:
                        l_el = art.locator(sel).first
                        if l_el.count() > 0:
                            h = l_el.get_attribute("href")
                            if h and "/job/" in h:
                                href = h
                                break

                    if href and not href.startswith("http"):
                        href = f"https://ph.jobstreet.com{href}"

                    comp_el = art.locator('[data-automation="jobCompany"], a[data-automation="jobCompany"]').first
                    company = (comp_el.text_content() or "").strip() if comp_el.count() > 0 else "Unknown"

                    loc_el = art.locator('[data-automation="jobLocation"], a[data-automation="jobLocation"]').first
                    location = (loc_el.text_content() or "").strip() if loc_el.count() > 0 else where

                    snippet_el = art.locator('[data-automation="jobCardDescription"], [data-automation="jobSnippet"]').first
                    snippet = (snippet_el.text_content() or "").strip() if snippet_el.count() > 0 else ""

                    description = snippet
                    if (
                        filters.title_is_relevant(title)
                        and filters.location_is_allowed(location)
                        and filters.looks_truncated(snippet)
                        and href
                    ):
                        full = fetch_full_description(href)
                        if full["description"] and len(full["description"]) > len(snippet):
                            description = full["description"]

                    jobs.append({
                        "company": company,
                        "title": title,
                        "location": location,
                        "url": href,
                        "posted_at": None,
                        "description": description,
                    })
            browser.close()
    except Exception as exc:
        print(f"[WARN] JobStreet PH scrape failed: {exc}", flush=True)

    return jobs



def fetch_indeed_ph(params: dict) -> list[dict]:
    """Fetch jobs from Indeed Philippines via Playwright browser scraping.
    Indeed discontinued public RSS feeds (404) and blocks plain HTTP (403/429),
    so headless browser rendering is used to extract job cards from search results.

    Accepted params:
        query    - job title / keyword string (e.g. "software developer")
        location - location string (e.g. "Philippines", "Metro Manila")
        sort     - "date" (default) or "relevance"
    """
    params = dict(params)
    query = params.get("query", "")
    location = params.get("location", "Philippines")
    sort = params.get("sort", "date")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[WARN] Indeed PH requires Playwright (pip install playwright && playwright install chromium). Skipping.", flush=True)
        return []

    jobs: list[dict] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(user_agent=USER_AGENT)
            url = f"https://ph.indeed.com/jobs?{urllib.parse.urlencode({'q': query, 'l': location, 'sort': sort})}"
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(2500)
            except Exception as exc:
                print(f"[WARN] Indeed PH navigation error: {exc}", flush=True)
                browser.close()
                return []

            cards = page.locator("div.cardOutline, .job_seen_beacon, td.resultContent, li:has(a[data-jk])").all()
            for card in cards:
                title_el = card.locator("a.jcs-JobTitle, h2.jobTitle a, a[data-jk]").first
                title = title_el.text_content().strip() if title_el.count() > 0 else ""
                if not title:
                    continue

                jk = title_el.get_attribute("data-jk") if title_el.count() > 0 else ""
                href = title_el.get_attribute("href") if title_el.count() > 0 else ""
                if not href and jk:
                    href = f"https://ph.indeed.com/viewjob?jk={jk}"
                elif href and not href.startswith("http"):
                    href = f"https://ph.indeed.com{href}"

                comp_el = card.locator("[data-testid='company-name'], .companyName").first
                company = comp_el.text_content().strip() if comp_el.count() > 0 else "Unknown"

                loc_el = card.locator("[data-testid='text-location'], .companyLocation").first
                loc = loc_el.text_content().strip() if loc_el.count() > 0 else location

                snippet_el = card.locator(".job-snippet, [data-testid='job-snippet']").first
                snippet = snippet_el.text_content().strip() if snippet_el.count() > 0 else ""

                description = snippet
                if (
                    filters.title_is_relevant(title)
                    and filters.location_is_allowed(loc)
                    and href
                ):
                    try:
                        title_el.click()
                        page.wait_for_timeout(600)
                        pane_el = page.locator("#jobDescriptionText, .jobsearch-JobComponent-description, #jobsearch-ViewjobPaneWrapper").first
                        if pane_el.count() > 0:
                            pane_text = pane_el.inner_text().strip()
                            if len(pane_text) > len(snippet):
                                description = _collapse_whitespace(pane_text)
                    except Exception:
                        pass

                jobs.append({
                    "company": company,
                    "title": title,
                    "location": loc,
                    "url": href,
                    "posted_at": None,
                    "description": description,
                })
            browser.close()
    except Exception as exc:
        print(f"[WARN] Indeed PH scrape failed: {exc}", flush=True)

    return jobs


_LINKEDIN_CARD_RE = re.compile(r"<li[^>]*>(.*?)</li>", re.DOTALL)
_LINKEDIN_TITLE_RE = re.compile(r"<h3[^>]*>(.*?)</h3>", re.DOTALL)
_LINKEDIN_COMPANY_RE = re.compile(r"<h4[^>]*>(.*?)</h4>", re.DOTALL)
_LINKEDIN_LOCATION_RE = re.compile(r'class="job-search-card__location"[^>]*>(.*?)</span>', re.DOTALL)
_LINKEDIN_URL_RE = re.compile(r'href="(https://[^"]*linkedin\.com/jobs/view/[^"]+)"')
_LINKEDIN_DATE_RE = re.compile(r'datetime="([^"]+)"')


def _clean_html_text(raw: str) -> str:
    clean = re.sub(r"<[^>]+>", " ", raw or "")
    return unescape(clean).strip()


def _parse_linkedin_html(html: str) -> list[dict]:
    """Extract job cards from LinkedIn Guest API search HTML response."""
    cards = _LINKEDIN_CARD_RE.findall(html)
    jobs: list[dict] = []
    for c in cards:
        title_m = _LINKEDIN_TITLE_RE.search(c)
        title = _clean_html_text(title_m.group(1)) if title_m else ""
        if not title:
            continue

        comp_m = _LINKEDIN_COMPANY_RE.search(c)
        company = _clean_html_text(comp_m.group(1)) if comp_m else "Unknown"

        loc_m = _LINKEDIN_LOCATION_RE.search(c)
        loc = _clean_html_text(loc_m.group(1)) if loc_m else "Philippines"

        link_m = _LINKEDIN_URL_RE.search(c)
        link = link_m.group(1).split("?")[0] if link_m else ""

        date_m = _LINKEDIN_DATE_RE.search(c)
        posted_at = date_m.group(1) if date_m else None

        jobs.append({
            "company": company,
            "title": title,
            "location": loc,
            "url": link,
            "posted_at": posted_at,
            "description": "",
        })
    return jobs


def fetch_linkedin_ph(params: dict) -> list[dict]:
    """Fetch jobs from LinkedIn Philippines via the fast public Guest API.
    Does NOT require Playwright or login credentials.
    
    Accepted params:
        keywords   - job title / keyword string
        location   - e.g. "Philippines", "Metro Manila"
        time_range - LinkedIn f_TPR value: r86400 = 24h, r604800 = 7d
        max_pages  - number of 10-result pages to fetch (default 2)
    """
    keywords = params.get("keywords", "software engineer")
    location = params.get("location", "Philippines")
    time_range = params.get("time_range", "r86400")
    max_pages = params.get("max_pages", 2)

    jobs: list[dict] = []
    seen_urls: set[str] = set()

    for page in range(max_pages):
        if page > 0:
            time.sleep(1.5)
        start = page * 10
        url = (
            "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?"
            + urllib.parse.urlencode({
                "keywords": keywords,
                "location": location,
                "f_TPR": time_range,
                "start": start,
            })
        )


        try:
            resp = httpx.get(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
                timeout=TIMEOUT,
                follow_redirects=True,
            )
            resp.raise_for_status()
            raw_jobs = _parse_linkedin_html(resp.text)
        except Exception as exc:
            print(f"[WARN] LinkedIn PH Guest API page {page+1} failed: {exc}", flush=True)
            break

        if not raw_jobs:
            break

        for j in raw_jobs:
            if j["url"] in seen_urls:
                continue
            seen_urls.add(j["url"])

            title = j["title"]
            loc = j["location"]
            job_url = j["url"]

            description = ""
            if (
                filters.title_is_relevant(title)
                and filters.location_is_allowed(loc)
                and job_url
            ):
                full = fetch_full_description(job_url)
                if full["description"]:
                    description = full["description"]

            jobs.append({
                "company": j["company"],
                "title": title,
                "location": loc,
                "url": job_url,
                "posted_at": j.get("posted_at"),
                "description": description,
            })

    return jobs


FETCHERS = {
    "jobstreet": fetch_jobstreet,
    "indeed": fetch_indeed_ph,
    "linkedin": fetch_linkedin_ph,
}


def fetch_aggregator(aggregator: dict) -> list[dict]:
    fetcher = FETCHERS.get(aggregator["type"])
    if fetcher is None:
        raise ValueError(f"No fetcher for aggregator type: {aggregator['type']}")
    jobs = fetcher(aggregator.get("params", {}))
    for j in jobs:
        j["source"] = aggregator["type"]
    return jobs