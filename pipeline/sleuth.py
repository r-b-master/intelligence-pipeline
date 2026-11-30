"""Stages 2 + 3 — Sleuth and Brief.

Stage 2 (triage, fast model): every raw item is judged keep/drop, given an importance
score, a theme, region and tags, and linked to duplicates of the same story.
Stage 3 (digest, stronger model): kept items are merged into stories and written up
as short bullet points, ordered by theme and importance.

Links are never written by the AI: it refers to item ids, and the code attaches the
real URLs, so every source link in the digest is exactly what the feed provided.
"""
import json
import os
import re

import anthropic

from .common import CONFIG, DIGEST_MODEL, THEMES, TRIAGE_MODEL

BATCH_SIZE = 120
MAX_DIGEST_ITEMS = 250


def _client():
    return anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])


def _ask_json(client, model: str, system: str, prompt: str, max_tokens: int):
    """Call the model and parse the JSON it returns (one retry on bad JSON)."""
    for attempt in range(2):
        resp = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        match = re.search(r"(\{.*\}|\[.*\])", text, re.S)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError:
                pass
        prompt += "\n\nYour previous answer was not valid JSON. Return ONLY valid JSON."
    raise ValueError("Model did not return valid JSON")


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (title or "").lower()).strip()


def _interests() -> str:
    return (CONFIG / "interests.md").read_text(encoding="utf-8")


# ---------- stage 2: triage ----------

TRIAGE_SYSTEM = """You are a meticulous intelligence analyst screening a daily feed of items
from international organisations, think tanks, institutions and media.
Judge each item strictly against the reader's interests below.

{interests}

Valid themes: {themes}
"""

TRIAGE_PROMPT = """Screen these items. For EVERY item return one object:
{{"id": str, "keep": bool, "importance": 1-5, "theme": one valid theme,
  "region": short region label (e.g. "EU", "Global", "Netherlands", "Middle East"),
  "tags": up to 5 short lowercase keywords,
  "duplicate_of": id of an EARLIER item in this list covering the same story, or null}}

Drop (keep=false) anything irrelevant per the reader's interests, or importance 1.
Return ONLY a JSON array.

ITEMS:
{items}
"""


def triage(items: list) -> list:
    client = _client()
    system = TRIAGE_SYSTEM.format(interests=_interests(), themes="; ".join(THEMES))
    by_id = {i["id"]: i for i in items}
    judged = []
    for start in range(0, len(items), BATCH_SIZE):
        batch = items[start:start + BATCH_SIZE]
        compact = [{"id": i["id"], "org": i["organisation"], "theme": i["theme"],
                    "title": i["title"], "summary": i["summary"][:300]} for i in batch]
        result = _ask_json(client, TRIAGE_MODEL, system,
                           TRIAGE_PROMPT.format(items=json.dumps(compact, ensure_ascii=False)),
                           max_tokens=16000)
        for r in result:
            if r.get("id") in by_id:
                judged.append({**by_id[r["id"]], **{k: r.get(k) for k in
                               ("keep", "importance", "region", "tags", "duplicate_of")},
                               "theme": r.get("theme") if r.get("theme") in THEMES
                               else by_id[r["id"]]["theme"]})
    print(f"[sleuth] triage kept {sum(1 for j in judged if j.get('keep'))} of {len(items)}")
    return judged


# ---------- stage 3: digest ----------

DIGEST_SYSTEM = """You write a daily intelligence briefing for a busy reader.
Style: fast, legible, neutral, factual. No hype, no opinion, no filler.

{interests}
"""

DIGEST_PROMPT = """Below are today's screened items (already filtered for relevance).
1. Merge items that cover the same story (across organisations) into ONE story.
2. For each story write a short headline and 1-2 bullet points (max ~30 words each)
   saying what happened and why it matters.
3. Group stories by theme; within a theme order by importance (5 first).
4. Also write "top_lines": the 3-5 most important developments of the day, one line each.
Never invent facts beyond the items. Never write URLs: refer to items by their ids.

Return ONLY JSON:
{{"top_lines": [{{"text": str, "ids": [item ids]}}],
  "sections": [{{"theme": str, "stories": [
      {{"headline": str, "bullets": [str], "importance": 1-5, "ids": [item ids]}}]}}]}}

ITEMS:
{items}
"""


def digest(kept: list) -> dict:
    kept = sorted(kept, key=lambda i: -(i.get("importance") or 0))[:MAX_DIGEST_ITEMS]
    compact = [{"id": i["id"], "org": i["organisation"], "theme": i["theme"],
                "importance": i.get("importance"), "title": i["title"],
                "summary": i["summary"][:400], "type": i["type"]} for i in kept]
    return _ask_json(_client(), DIGEST_MODEL, DIGEST_SYSTEM.format(interests=_interests()),
                     DIGEST_PROMPT.format(items=json.dumps(compact, ensure_ascii=False)),
                     max_tokens=16000)


def run(raw: dict) -> dict:
    # cheap exact-duplicate removal before spending any AI calls
    unique, titles = [], set()
    for item in raw["items"]:
        key = _norm(item["title"])
        if key and key in titles:
            continue
        titles.add(key)
        unique.append(item)

    if not unique:
        return {"items": [], "digest": {"top_lines": [], "sections": []}}

    judged = triage(unique)
    kept = [j for j in judged if j.get("keep") and not j.get("duplicate_of")]
    # duplicates are not lost: their links are attached to the story they duplicate
    dupes = {}
    for j in judged:
        if j.get("keep") and j.get("duplicate_of"):
            dupes.setdefault(j["duplicate_of"], []).append(j["id"])
    for k in kept:
        k["duplicate_ids"] = dupes.get(k["id"], [])

    result = digest(kept) if kept else {"top_lines": [], "sections": []}
    return {"items": judged, "digest": result}
