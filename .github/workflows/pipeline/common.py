"""Shared paths and helpers."""
import datetime as dt
import gzip
import json
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
ARCHIVE = ROOT / "archive"
TZ = ZoneInfo("Europe/Amsterdam")

def _load_themes() -> list:
    """Themes come from config/feeds.csv, in the order they first appear there.
    To add a theme, just use a new theme name in feeds.csv."""
    import csv
    themes = []
    with open(CONFIG / "feeds.csv", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            theme = (row.get("theme") or "").strip()
            if theme and theme not in themes:
                themes.append(theme)
    return themes


THEMES = _load_themes()

# config/settings.json: briefing title and collection options
_SETTINGS = json.loads((CONFIG / "settings.json").read_text(encoding="utf-8")) \
    if (CONFIG / "settings.json").exists() else {}
TITLE = _SETTINGS.get("title", "Daily briefing")
# news_fallback: follow an organisation through a Google News search on its name
#   "on_error" — only when its own feed or website fails (blocked, down)
#   "no_feed"  — whenever it has no working feed of its own (instead of scraping)
#   false      — never
_nf = _SETTINGS.get("news_fallback", False)
NEWS_FALLBACK = "no_feed" if _nf is True else (_nf or "")
NEWS_LANGUAGE = _SETTINGS.get("news_language", "en-GB:GB")

# Models used for the two AI steps. Cheap/fast for sorting, stronger for writing.
TRIAGE_MODEL = "claude-haiku-5-5"
DIGEST_MODEL = "claude-sonnet-5-5"


# Ranking: each criterion is scored 1-5 by the AI (definitions in config/ranking.md).
# The weights decide how much each counts in the final 0-100 score; they must add up to 1.
RANK_WEIGHTS = {"urgency": 0.35, "europe": 0.35, "value": 0.30}
RANK_LABELS = {"urgency": "Urgency", "europe": "Europe relevance", "value": "Professional value"}


def rank_score(scores: dict) -> int:
    """Combine 1-5 criterion scores into one 0-100 score."""
    total = 0.0
    for key, weight in RANK_WEIGHTS.items():
        value = min(max(int(scores.get(key) or 1), 1), 5)
        total += weight * (value - 1) / 4
    return round(total * 100)


def importance_from_score(score: int) -> int:
    """Map a 0-100 score onto the 1-5 importance scale used for colour coding."""
    return 5 if score >= 80 else 4 if score >= 60 else 3 if score >= 40 else 2 if score >= 20 else 1


def today() -> dt.date:
    return dt.datetime.now(TZ).date()


def archive_file(kind: str, date: dt.date, ext: str) -> Path:
    """archive/<kind>/YYYY/MM/YYYY-MM-DD.<ext>"""
    path = ARCHIVE / kind / f"{date:%Y}" / f"{date:%m}" / f"{date.isoformat()}.{ext}"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def read_json(path: Path, default):
    """Reads .json, or .json.gz (compressed) when the name ends in .gz."""
    if path.exists():
        if path.suffix == ".gz":
            with gzip.open(path, "rt", encoding="utf-8") as f:
                return json.load(f)
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".gz":
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        return
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
