"""Crawler worker: picks up queued jobs from MySQL and scrapes them.

Usage: python crawler.py          (keeps running, waiting for jobs)
       python crawler.py --once   (process what is queued, then exit)
"""
import hashlib
import ipaddress
import json
import os
import socket
import sys
import time
from collections import deque
from urllib.parse import urldefrag, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

from migrate import connect

USER_AGENT = "SimpleCrawler/1.0"
TIMEOUT = 10                      # seconds per network operation
MAX_BYTES = 2 * 1024 * 1024       # largest page body stored
MAX_REDIRECTS = 5
DELAY = float(os.getenv("CRAWL_DELAY", "0.5"))
# Only for local testing: lets the crawler reach localhost and private networks.
ALLOW_PRIVATE = os.getenv("ALLOW_PRIVATE") == "1"


def normalize_url(url, base=None):
    """Return a canonical absolute http(s) URL, or None if it is unusable."""
    try:
        url = url.strip()
        if base:
            url = urljoin(base, url)
        parts = urlsplit(urldefrag(url).url)
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port
        if scheme not in ("http", "https") or not host or parts.username:
            return None
        netloc = f"[{host}]" if ":" in host else host
        if port and port != {"http": 80, "https": 443}[scheme]:
            netloc += f":{port}"
        result = urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))
    except ValueError:
        return None
    return result if len(result) <= 2048 else None


def check_public(url):
    """Refuse URLs that point at internal addresses (SSRF protection)."""
    if ALLOW_PRIVATE:
        return
    host = urlsplit(url).hostname
    for info in socket.getaddrinfo(host, None):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError(f"blocked non-public address for {host}")


def fetch(session, url):
    """GET a URL, checking every redirect hop. Returns (response, body, final_url)."""
    for _ in range(MAX_REDIRECTS + 1):
        check_public(url)
        with session.get(url, timeout=TIMEOUT, stream=True, allow_redirects=False) as resp:
            if resp.is_redirect:
                url = normalize_url(resp.headers["Location"], url)
                if not url:
                    raise ValueError("redirect to an unsupported URL")
                continue
            body = bytearray()
            for chunk in resp.iter_content(65536):
                body.extend(chunk)
                if len(body) >= MAX_BYTES:
                    break
            return resp, bytes(body[:MAX_BYTES]), url
    raise ValueError("too many redirects")


def robots_block_reason(session, url, cache):
    """Return why robots.txt stops us from fetching url, or None if it is allowed."""
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    if origin not in cache:
        rules = RobotFileParser()
        try:
            resp, body, _ = fetch(session, origin + "/robots.txt")
            if resp.status_code >= 500:
                cache[origin] = f"skipped: robots.txt returned HTTP {resp.status_code}"
            elif resp.status_code >= 400:
                rules.allow_all = True
                cache[origin] = rules
            else:
                rules.parse(body.decode("utf-8", "replace").splitlines())
                cache[origin] = rules
        except (requests.RequestException, ValueError, OSError) as exc:
            cache[origin] = str(exc)[:1000]
    rules = cache[origin]
    if isinstance(rules, str):
        return rules
    return None if rules.can_fetch(USER_AGENT, url) else "skipped: robots.txt"


def parse_html(body, base_url):
    soup = BeautifulSoup(body, "html.parser")
    base_tag = soup.find("base", href=True)
    base = urljoin(base_url, base_tag["href"]) if base_tag else base_url

    links = []
    for tag in soup.find_all(["a", "area"], href=True):
        link = normalize_url(tag["href"], base)
        if link:
            links.append(link)

    title = soup.title.get_text(strip=True) if soup.title else None
    meta = soup.find("meta", attrs={"name": "description"})
    description = meta.get("content") if meta else None
    html = str(soup)
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()

    return {
        "title": title[:10000] if title else None,
        "description": description[:10000] if description else None,
        "text_content": soup.get_text(" ", strip=True),
        "html": html,
        "links": list(dict.fromkeys(links)),   # unique, original order
    }


def scrape(session, url):
    """Scrape one URL. Errors are recorded on the page instead of raised."""
    page = dict.fromkeys(("status_code", "content_type", "title", "description",
                          "text_content", "html", "error"))
    page["links"], page["final_url"] = [], url
    try:
        resp, body, final_url = fetch(session, url)
        content_type = resp.headers.get("Content-Type", "")
        page.update(status_code=resp.status_code, final_url=final_url,
                    content_type=content_type[:255])
        if "html" in content_type.lower():
            page.update(parse_html(body, final_url))
        elif content_type.lower().startswith("text/"):
            page["text_content"] = body.decode("utf-8", "replace")
    except (requests.RequestException, ValueError, OSError) as exc:
        page["error"] = str(exc)[:1000]
    return page


def save_page(db, job_id, url, depth, page):
    columns = ("status_code", "content_type", "title", "description",
               "text_content", "html", "links", "error")
    values = [json.dumps(page[c]) if c == "links" else page[c] for c in columns]
    with db.cursor() as cur:
        cur.execute(
            f"INSERT INTO pages (job_id, url, url_hash, depth, {', '.join(columns)}) "
            f"VALUES ({', '.join(['%s'] * 12)}) "
            "ON DUPLICATE KEY UPDATE "
            + ", ".join(f"{c}=VALUES({c})" for c in columns),
            [job_id, url, hashlib.sha256(url.encode()).hexdigest(), depth, *values],
        )


def crawl(db, job):
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    start = normalize_url(job["start_url"])
    if not start:
        raise ValueError("invalid start URL")

    queue, seen, robots = deque([(start, 0)]), {start}, {}
    start_host = urlsplit(start).hostname
    count = 0

    while queue and count < job["max_pages"]:
        url, depth = queue.popleft()
        reason = robots_block_reason(session, url, robots)
        if not reason:
            page = scrape(session, url)
        else:
            page = dict.fromkeys(("status_code", "content_type", "title",
                                  "description", "text_content", "html"))
            page.update(links=[], final_url=url, error=reason)
        save_page(db, job["id"], url, depth, page)
        count += 1
        seen.add(page["final_url"])
        if depth == 0:
            # If the start URL redirects (example.com -> www.example.com), follow it.
            start_host = urlsplit(page["final_url"]).hostname
        print(f"job {job['id']} [{count}] depth={depth} {page['status_code']} {url}", flush=True)

        if depth < job["max_depth"]:
            for link in page["links"]:
                if link in seen:
                    continue
                if job["same_domain"] and urlsplit(link).hostname != start_host:
                    continue
                seen.add(link)
                queue.append((link, depth + 1))
        time.sleep(DELAY)


def claim_job(db):
    """Atomically take the oldest queued job, so several workers can run safely."""
    with db.cursor() as cur:
        cur.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1")
        job = cur.fetchone()
        if job and cur.execute(
            "UPDATE jobs SET status='running' WHERE id=%s AND status='queued'", (job["id"],)
        ):
            return job
    return None


def finish_job(job_id, status, error=None):
    # A fresh connection, in case the failure was the database connection itself.
    with connect() as db, db.cursor() as cur:
        cur.execute(
            "UPDATE jobs SET status=%s, error=%s, finished_at=NOW() WHERE id=%s",
            (status, error, job_id),
        )


def main():
    once = "--once" in sys.argv
    print("Crawler waiting for jobs...", flush=True)
    while True:
        with connect() as db:
            job = claim_job(db)
            if job:
                try:
                    crawl(db, job)
                    finish_job(job["id"], "done")
                except KeyboardInterrupt:
                    finish_job(job["id"], "queued")   # pick it up again next start
                    raise
                except Exception as exc:
                    finish_job(job["id"], "failed", str(exc)[:1000])
                    print(f"job {job['id']} failed: {exc}", file=sys.stderr, flush=True)
        if not job:
            if once:
                break
            time.sleep(2)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped.")
