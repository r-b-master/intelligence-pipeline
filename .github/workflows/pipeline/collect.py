"""Stage 1 — Collect.

For every organisation in config/feeds.csv:
  1. Use its feed_url if one is filled in, otherwise auto-discover an RSS/Atom feed
     on its website (result cached in config/feeds_discovered.json).
  2. If no feed exists, fall back to scraping its homepage for new article links.
Everything new since the last run goes into archive/raw/YYYY/MM/<date>.json.
A per-organisation status report is written to archive/feed_status.csv.
"""
import csv
import datetime as dt
import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote_plus, urljoin, urlparse

import feedparser
import requests
from bs4 import BeautifulSoup

from .common import (ARCHIVE, CONFIG, NEWS_FALLBACK, NEWS_LANGUAGE, archive_file,
                     read_json, today, write_json)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml,application/rss+xml;q=0.9,*/*;q=0.8",
}
TIMEOUT = 20
LOOKBACK_HOURS = 36           # items older than this are ignored
REDISCOVER_AFTER_DAYS = 7     # re-try sites without a feed once a week
SEEN_KEEP_DAYS = 120          # how long we remember links already collected
COMMON_FEED_PATHS = [
    "feed", "feed/", "rss", "rss.xml", "feed.xml", "atom.xml", "index.xml",
    "news/rss", "en/rss", "rss/news", "news/feed", "feeds/all.rss", "en/feed",
]
SCRAPE_HINTS = re.compile(
    r"news|press|publication|analysis|report|commentary|insight|article|blog|"
    r"research|paper|brief|statement|speech|story|opinion|update|20\d\d",
    re.I,
)

DISCOVERED_PATH = CONFIG / "feeds_discovered.json"
SEEN_PATH = ARCHIVE / "state" / "seen.json"
SCRAPE_BASELINE_PATH = ARCHIVE / "state" / "scrape_baseline.json"


# ---------- helpers ----------

def item_id(link: str) -> str:
    return hashlib.sha1(link.strip().encode("utf-8")).hexdigest()[:12]


def clean_text(html: str, limit: int = 600) -> str:
    text = BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text)
    return text[:limit]


def media_type(link: str, entry=None) -> str:
    low = link.lower()
    if low.endswith(".pdf"):
        return "pdf"
    if any(h in low for h in ("youtube.com", "youtu.be", "vimeo.com")):
        return "video"
    if entry is not None:
        for enc in entry.get("enclosures", []) or []:
            t = (enc.get("type") or "").lower()
            if t.startswith("video"):
                return "video"
            if t.startswith("audio"):
                return "podcast"
            if "pdf" in t:
                return "pdf"
    return "article"


def get(url: str):
    return requests.get(url, headers=HEADERS, timeout=TIMEOUT, allow_redirects=True)


def site_url(website: str) -> str:
    return website if website.startswith("http") else "https://" + website


def looks_like_feed(url: str) -> bool:
    try:
        r = get(url)
        if r.status_code != 200:
            return False
        parsed = feedparser.parse(r.content)
        return len(parsed.entries) > 0
    except Exception:
        return False


def discover_feed(website: str):
    base = site_url(website)
    candidates = []
    try:
        r = get(base)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, "html.parser")
            for link in soup.find_all("link"):
                rel = " ".join(link.get("rel") or []).lower()
                typ = (link.get("type") or "").lower()
                if "alternate" in rel and ("rss" in typ or "atom" in typ) and link.get("href"):
                    candidates.append(urljoin(r.url, link["href"]))
            base = r.url
    except Exception:
        pass
    root = f"{urlparse(base).scheme}://{urlparse(base).netloc}/"
    section = base.rstrip("/") + "/"
    for path in COMMON_FEED_PATHS:
        candidates.append(urljoin(section, path))
        candidates.append(urljoin(root, path))
    seen = set()
    for c in candidates:
        if c in seen:
            continue
        seen.add(c)
        if looks_like_feed(c):
            return c
    return None


def news_feed_url(name: str, language: str = "", query: str = "") -> str:
    """Google News search feed for an organisation: recent news mentioning it by name.
    Used when an organisation has no feed of its own (settings.json: news_fallback)."""
    search = re.sub(r"\s*\(.*?\)", "", name).strip()      # "Strategy& (PwC)" -> "Strategy&"
    lang, country = (language or NEWS_LANGUAGE).split(":")
    query = quote_plus(f'{query or chr(34) + search + chr(34)} when:2d')
    return (f"https://news.google.com/rss/search?q={query}"
            f"&hl={lang}&gl={country}&ceid={country}:{lang.split('-')[0]}")


# ---------- feed + scrape readers ----------

def read_feed(org: dict, feed_url: str, cutoff: dt.datetime) -> list:
    r = get(feed_url)
    r.raise_for_status()
    parsed = feedparser.parse(r.content)
    items = []
    for e in parsed.entries:
        link = e.get("link") or ""
        if not link:
            continue
        stamp = e.get("published_parsed") or e.get("updated_parsed")
        published = dt.datetime(*stamp[:6], tzinfo=dt.timezone.utc) if stamp else None
        if published and published < cutoff:
            continue
        items.append({
            "id": item_id(link),
            "organisation": org["organisation"],
            "theme": org["theme"],
            "title": clean_text(e.get("title", ""), 300),
            "link": link,
            "published": published.isoformat() if published else None,
            "summary": clean_text(e.get("summary", "") or e.get("description", "")),
            "type": media_type(link, e),
            "source": "rss",
        })
    return items


def scrape_page(org: dict, baseline: dict) -> list:
    """Fallback for sites without a feed: report article-like links not seen before.
    The first time a site is scraped we only record a baseline (no flood of old links)."""
    url = site_url(org["website"])
    r = get(url)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    host = urlparse(r.url).netloc
    found = {}
    for a in soup.find_all("a", href=True):
        text = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        href = urljoin(r.url, a["href"]).split("#")[0]
        if len(text) < 35 or urlparse(href).netloc != host:
            continue
        if not SCRAPE_HINTS.search(href):
            continue
        found[href] = text[:300]
    key = org["organisation"]
    known = set(baseline.get(key, []))
    first_time = key not in baseline
    baseline[key] = sorted(set(found) | known)[-500:]
    if first_time:
        return []
    return [{
        "id": item_id(link),
        "organisation": org["organisation"],
        "theme": org["theme"],
        "title": title,
        "link": link,
        "published": None,
        "summary": "",
        "type": media_type(link),
        "source": "scraped",
    } for link, title in found.items() if link not in known]


# ---------- main ----------

def load_orgs() -> list:
    with open(CONFIG / "feeds.csv", encoding="utf-8") as f:
        return [row for row in csv.DictReader(f) if row.get("organisation")]


def resolve_feeds(orgs: list) -> dict:
    """Return {organisation: feed_url or None}, discovering where needed."""
    cache = read_json(DISCOVERED_PATH, {})
    now = today()

    def resolve(org):
        name = org["organisation"]
        if (org.get("feed_url") or "").strip():
            return name, {"feed": org["feed_url"].strip(), "checked": now.isoformat(), "manual": True}
        entry = cache.get(name)
        if entry:
            stale = (now - dt.date.fromisoformat(entry["checked"])).days >= REDISCOVER_AFTER_DAYS
            if entry.get("feed") or not stale:
                return name, entry
        return name, {"feed": discover_feed(org["website"]), "checked": now.isoformat()}

    with ThreadPoolExecutor(max_workers=20) as pool:
        for name, entry in pool.map(resolve, orgs):
            cache[name] = entry
    write_json(DISCOVERED_PATH, cache)
    return {name: e.get("feed") for name, e in cache.items()}


def run() -> dict:
    date = today()
    orgs = load_orgs()
    feeds = resolve_feeds(orgs)
    seen = read_json(SEEN_PATH, {})
    baseline = read_json(SCRAPE_BASELINE_PATH, {})
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=LOOKBACK_HOURS)
    status_rows = []

    def via_news(org, why):
        news = news_feed_url(org["organisation"], (org.get("news_language") or "").strip(),
                             (org.get("news_query") or "").strip())
        items = read_feed(org, news, cutoff)
        for i in items:
            i["source"] = "google-news"
        return org, news, f"Google News ({why})", items

    def read_feeds(org, feed):
        """feed_url may hold several feeds separated by '|'. Works if at least one does."""
        items, errors = [], []
        for url in [u.strip() for u in feed.split("|") if u.strip()]:
            try:
                items += read_feed(org, url, cutoff)
            except Exception as exc:
                errors.append(exc)
        if errors and len(errors) == len([u for u in feed.split("|") if u.strip()]):
            raise errors[0]
        return items

    def work(org):
        feed = feeds.get(org["organisation"])
        # a row's own news_fallback (feeds.csv) overrides the setting in settings.json
        mode = (org.get("news_fallback") or "").strip() or NEWS_FALLBACK
        try:
            if feed:
                return org, feed, "RSS found", read_feeds(org, feed)
            if mode == "no_feed":
                return via_news(org, "no own feed")
            return org, None, "Scraped (no feed)", scrape_page(org, baseline)
        except Exception as exc:  # one broken source must not stop the run
            if mode:
                try:
                    return via_news(org, f"own site failed: {type(exc).__name__}")
                except Exception:
                    pass
            return org, feed, f"Error: {type(exc).__name__}", []

    all_items = []
    with ThreadPoolExecutor(max_workers=20) as pool:
        for org, feed, status, items in pool.map(work, orgs):
            new = [i for i in items if i["id"] not in seen]
            for i in new:
                seen[i["id"]] = date.isoformat()
            all_items.extend(new)
            status_rows.append([org["theme"], org["organisation"], org["website"],
                                feed or "", status, len(new)])

    # forget very old links so the state file stays small
    keep_from = (date - dt.timedelta(days=SEEN_KEEP_DAYS)).isoformat()
    seen = {k: v for k, v in seen.items() if v >= keep_from}
    write_json(SEEN_PATH, seen)
    write_json(SCRAPE_BASELINE_PATH, baseline)

    with open(ARCHIVE / "feed_status.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["theme", "organisation", "website", "feed_url", "status", "new_items_today"])
        w.writerows(sorted(status_rows))

    # sources marked "core" in feeds.csv get priority in the digest
    priority = {o["organisation"]: (o.get("priority") or "").strip().lower() for o in orgs}
    for i in all_items:
        i["priority"] = priority.get(i["organisation"], "")

    # a second run on the same day keeps what the first run already collected
    # (raw files are compressed; an uncompressed file from older versions is read too)
    raw_path = archive_file("raw", date, "json.gz")
    old_plain = raw_path.with_suffix("")
    earlier = read_json(raw_path, None) or read_json(old_plain, {})
    earlier = earlier.get("items", [])
    if old_plain.exists():
        old_plain.unlink()
    if earlier:
        have = {i["id"] for i in earlier}
        all_items = earlier + [i for i in all_items if i["id"] not in have]

    raw = {
        "date": date.isoformat(),
        "collected_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "sources": len(orgs),
        "sources_with_errors": sum(1 for r in status_rows if r[4].startswith("Error")),
        "items": all_items,
    }
    write_json(raw_path, raw)
    print(f"[collect] {len(all_items)} items for today from {len(orgs)} sources "
          f"({raw['sources_with_errors']} sources failed)")
    return raw
