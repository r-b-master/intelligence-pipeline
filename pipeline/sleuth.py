"""Stages 2 + 3 — Sleuth and Brief.

Stage 2 (triage, fast model): every raw item is judged keep/drop, given an importance
score, a theme, region and tags, and linked to duplicates of the same story.
Stage 3 (digest, stronger model): kept items are merged into stories and written up
as short bullet points, ordered by theme and importance.

The models answer through a "tool" with a fixed schema, so the reply always arrives
as structured data instead of free text that has to be parsed.

Links are never written by the AI: it refers to item ids, and the code attaches the
real URLs, so every source link in the digest is exactly what the feed provided.
"""
import json
import os
import re

from concurrent.futures import ThreadPoolExecutor

import anthropic

from .common import CONFIG, DIGEST_MODEL, THEMES, TRIAGE_MODEL

BATCH_SIZE = 50           # items per triage call (small = short, reliable answers)
MAX_TOKENS = 16000


def _client():
    return anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"], max_retries=4)


def _ask_tool(client, model: str, system: str, prompt: str, tool: dict) -> dict:
    """Have the model answer by filling in `tool`'s schema; return that data.
    Some models don't allow a forced tool choice; for those we ask instead of force."""
    kwargs = dict(model=model, max_tokens=MAX_TOKENS, system=system, tools=[tool],
                  messages=[{"role": "user", "content": prompt}])
    try:
        resp = client.messages.create(
            tool_choice={"type": "tool", "name": tool["name"]}, **kwargs)
    except anthropic.BadRequestError as exc:
        if "tool_choice" not in str(exc):
            raise
        kwargs["messages"] = [{"role": "user", "content":
                               prompt + f"\n\nRespond ONLY by calling the `{tool['name']}` tool."}]
        resp = client.messages.create(tool_choice={"type": "auto"}, **kwargs)
    if resp.stop_reason == "max_tokens":
        raise ValueError("answer was cut off (too long)")
    for block in resp.content:
        if getattr(block, "type", "") == "tool_use":
            return block.input
    raise ValueError(f"no structured answer (stop_reason={resp.stop_reason})")


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (title or "").lower()).strip()


def _interests() -> str:
    return (CONFIG / "interests.md").read_text(encoding="utf-8")


# ---------- stage 2: triage ----------

TRIAGE_SYSTEM = """You are a meticulous intelligence analyst screening a daily feed of items
from international organisations, think tanks, institutions and media.
Judge each item strictly against the reader's interests below.

{interests}
"""

TRIAGE_PROMPT = """Screen every item below and record one judgement per item.
- keep=false for anything irrelevant per the reader's interests, or importance 1.
- duplicate_of: the id of an EARLIER item in this list about the same story, else null.
- title_en: the item's title in English (translate it if it is in Dutch, German or any
  other language; copy it unchanged if it is already English).

ITEMS:
{items}
"""

TRIAGE_TOOL = {
    "name": "record_judgements",
    "description": "Record the screening judgement for every item.",
    "input_schema": {
        "type": "object",
        "properties": {
            "judgements": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "keep": {"type": "boolean"},
                        "importance": {"type": "integer", "minimum": 1, "maximum": 5},
                        "theme": {"type": "string", "enum": THEMES},
                        "region": {"type": "string", "description": "e.g. EU, Global, Netherlands"},
                        "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
                        "duplicate_of": {"type": ["string", "null"]},
                        "title_en": {"type": "string", "description": "title in English"},
                    },
                    "required": ["id", "keep", "importance", "theme", "title_en"],
                },
            }
        },
        "required": ["judgements"],
    },
}


def _triage_batch(client, system, batch) -> list:
    compact = [{"id": i["id"], "org": i["organisation"], "theme": i["theme"],
                "title": i["title"], "summary": i["summary"][:300]} for i in batch]
    data = _ask_tool(client, TRIAGE_MODEL, system,
                     TRIAGE_PROMPT.format(items=json.dumps(compact, ensure_ascii=False)),
                     TRIAGE_TOOL)
    return data.get("judgements", [])


def triage(items: list) -> list:
    client = _client()
    system = TRIAGE_SYSTEM.format(interests=_interests())
    by_id = {i["id"]: i for i in items}
    results = {}

    def run_batch(batch):
        try:
            for r in _triage_batch(client, system, batch):
                if r.get("id") in by_id:
                    results[r["id"]] = r
        except Exception as exc:
            if len(batch) > 5:          # split and try again in smaller pieces
                mid = len(batch) // 2
                run_batch(batch[:mid])
                run_batch(batch[mid:])
            else:
                print(f"[sleuth] WARNING: could not screen {len(batch)} items: {exc}")

    for start in range(0, len(items), BATCH_SIZE):
        run_batch(items[start:start + BATCH_SIZE])

    judged = []
    for item in items:
        r = results.get(item["id"])
        if r is None:   # never judged: kept in the archive, left out of the digest
            judged.append({**item, "keep": False, "triage_failed": True})
            continue
        judged.append({
            **item,
            "keep": bool(r.get("keep")),
            "importance": r.get("importance"),
            "theme": r.get("theme") if r.get("theme") in THEMES else item["theme"],
            "region": r.get("region"),
            "tags": r.get("tags") or [],
            "duplicate_of": r.get("duplicate_of"),
            "title_en": r.get("title_en") or item["title"],
        })
    kept = sum(1 for j in judged if j.get("keep"))
    failed = sum(1 for j in judged if j.get("triage_failed"))
    print(f"[sleuth] triage kept {kept} of {len(items)} ({failed} could not be screened)")
    return judged


# ---------- stage 3: digest (one writer call per theme) ----------

STORIES_PER_THEME = 5     # most stories any theme gets in the morning digest
ITEMS_PER_THEME = 60      # most kept items sent to the writer for one theme

DIGEST_SYSTEM = """You write one section of a daily intelligence briefing for a busy reader.
Style: fast, legible, neutral, factual. No hype, no opinion, no filler.
Always write in English. Many sources are in Dutch, German, French or other languages:
translate their content faithfully; keep official names (laws, bodies) recognisable,
e.g. "Tweede Kamer (Dutch House of Representatives)".

{interests}
"""

THEME_PROMPT = """Today's screened items for the theme "{theme}" (already filtered for relevance).
1. Merge items that cover the same story (across organisations) into ONE story.
2. For each story write a short headline and 1-2 bullet points (max ~30 words each)
   saying what happened and why it matters.
3. Return at most {n} stories, most important first. When stories are equally
   important, prefer those from sources marked priority "core".
Never invent facts beyond the items. Refer to sources only by item ids.

ITEMS:
{items}
"""

ID_LIST = {"type": "array", "items": {"type": "string"}}
THEME_TOOL = {
    "name": "write_section",
    "description": "Write the stories for one theme of the briefing.",
    "input_schema": {
        "type": "object",
        "properties": {"stories": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "headline": {"type": "string"},
                "bullets": {"type": "array", "items": {"type": "string"}},
                "importance": {"type": "integer", "minimum": 1, "maximum": 5},
                "ids": ID_LIST,
            },
            "required": ["headline", "bullets", "importance", "ids"]}}},
        "required": ["stories"],
    },
}

TOP_PROMPT = """Here are all stories in today's briefing, numbered.
Pick the 3-5 most important developments of the day and write one line for each.

STORIES:
{stories}
"""

TOP_TOOL = {
    "name": "write_top_lines",
    "description": "Write the top lines of the day.",
    "input_schema": {
        "type": "object",
        "properties": {"top_lines": {"type": "array", "items": {
            "type": "object",
            "properties": {"text": {"type": "string"},
                           "story": {"type": "integer", "description": "story number"}},
            "required": ["text", "story"]}}},
        "required": ["top_lines"],
    },
}


def _fallback_section(items: list) -> list:
    """If the writer fails for a theme, still list its most important items."""
    return [{"headline": i.get("title_en") or i["title"],
             "bullets": [i["summary"][:200]] if i["summary"] else [],
             "importance": i.get("importance") or 2, "ids": [i["id"]]}
            for i in items[:STORIES_PER_THEME]]


def _write_section(client, system, theme, items) -> dict:
    items = sorted(items, key=lambda i: (-(i.get("importance") or 0),
                                         i.get("priority") != "core"))[:ITEMS_PER_THEME]
    compact = [{"id": i["id"], "org": i["organisation"], "priority": i.get("priority") or "",
                "importance": i.get("importance"), "title": i.get("title_en") or i["title"],
                "original_title": i["title"], "summary": i["summary"][:400],
                "type": i["type"]} for i in items]
    try:
        data = _ask_tool(client, DIGEST_MODEL, system,
                         THEME_PROMPT.format(theme=theme, n=STORIES_PER_THEME,
                                             items=json.dumps(compact, ensure_ascii=False)),
                         THEME_TOOL)
        stories = data.get("stories", [])[:STORIES_PER_THEME]
    except Exception as exc:
        print(f"[sleuth] WARNING: writer failed for '{theme}' ({exc}); plain list used")
        stories = _fallback_section(items)
    stories.sort(key=lambda s: -(s.get("importance") or 0))
    return {"theme": theme, "stories": stories}


def digest(kept: list) -> dict:
    client = _client()
    system = DIGEST_SYSTEM.format(interests=_interests())
    by_theme = {}
    for i in kept:
        by_theme.setdefault(i["theme"], []).append(i)
    themes = [t for t in THEMES if t in by_theme]
    with ThreadPoolExecutor(max_workers=4) as pool:
        sections = list(pool.map(lambda t: _write_section(client, system, t, by_theme[t]), themes))

    numbered = [(s["theme"], st) for s in sections for st in s["stories"]]
    top_lines = []
    if numbered:
        listing = "\n".join(f"{n}. [{t}] (importance {st.get('importance')}) {st['headline']}"
                             for n, (t, st) in enumerate(numbered))
        try:
            data = _ask_tool(client, DIGEST_MODEL, system,
                             TOP_PROMPT.format(stories=listing), TOP_TOOL)
            for line in data.get("top_lines", [])[:5]:
                n = line.get("story")
                if isinstance(n, int) and 0 <= n < len(numbered):
                    top_lines.append({"text": line["text"], "ids": numbered[n][1]["ids"]})
        except Exception as exc:
            print(f"[sleuth] WARNING: top lines failed ({exc})")
    print(f"[sleuth] wrote {len(numbered)} stories across {len(sections)} themes")
    return {"top_lines": top_lines, "sections": sections}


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
