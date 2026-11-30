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

THEMES = [
    "European business world",
    "Dutch & DACH finance",
    "European geopolitics & security",
    "European Union",
    "International business",
    "International energy markets",
    "International financial systems",
    "European foreign policy",
    "International technology updates",
    "International geopolitics & geoeconomics",
    "International conflict & wars",
    "International political events",
    "UN & global governance",
    "Climate change & resilience",
    "International technology & AI",
    "Asia–Europe & Global South",
    "Dutch government & policy",
    "Cities & local governance",
    "Migration & social cohesion",
    "Responsible business & ESG",
    "Culture & creative economy",
    "Data for public good",
    "Public sector innovation",
]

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
