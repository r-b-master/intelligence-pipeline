"""Stage 4 — Archive and deliver.

Writes, for each day:
  archive/digests/YYYY/MM/<date>.md       readable briefing (opens nicely on GitHub)
  archive/processed/YYYY/MM/<date>.json.gz every judged item with tags (compressed, for data scans)
  archive/latest.md                       always today's briefing
Then (if configured) appends one row per story to the Google Sheet index,
and emails the briefing.
"""
import html
import json
import re
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from .common import ARCHIVE, RANK_LABELS, THEMES, TITLE, archive_file, today, write_json

TYPE_ICON = {"pdf": "📄", "video": "🎥", "podcast": "🎧", "article": ""}
STARS = {5: "🔴", 4: "🟠", 3: "🟡", 2: "⚪", 1: "⚪"}


def _badge(story) -> str:
    """e.g. '🔴 86' — colour by importance, number = ranking score (0-100)."""
    return f"{STARS.get(story.get('importance', 2), '')} {story.get('score', '')}".strip()


def _subscores(story) -> str:
    s = story.get("scores") or {}
    return f"U{s.get('urgency', '-')} · E{s.get('europe', '-')} · V{s.get('value', '-')}"


def _sources(ids, by_id):
    """All source links for a story, including duplicates merged into it."""
    out, seen = [], set()
    for i in ids:
        for sid in [i] + by_id.get(i, {}).get("duplicate_ids", []):
            item = by_id.get(sid)
            if item and item["link"] not in seen:
                seen.add(item["link"])
                out.append(item)
    return out


def _ordered_sections(digest):
    order = {t: n for n, t in enumerate(THEMES)}
    return sorted(digest.get("sections", []), key=lambda s: order.get(s.get("theme"), 99))


def render_markdown(date, digest, by_id, stats) -> str:
    lines = [f"# {TITLE} — {date:%A %d %B %Y}", "",
             f"_{stats['kept']} stories from {stats['collected']} new items "
             f"across {stats['sources']} sources._", ""]
    if digest.get("top_lines"):
        lines += ["## Top of the day", ""]
        for t in digest["top_lines"]:
            links = " ".join(f"[{s['organisation']}]({s['link']})"
                             for s in _sources(t.get("ids", []), by_id)[:3])
            lines.append(f"- **{t['text']}** {links}")
        lines.append("")
    if digest.get("ranking"):
        lines += ["## Today's ranking", "",
                  "_Score 0–100 from U = urgency, E = Europe relevance, "
                  "V = value for business, strategy and policy (each 1–5)._", "",
                  "| # | Score | Story | Theme | U·E·V |", "|---|---|---|---|---|"]
        for n, st in enumerate(digest["ranking"], 1):
            src = _sources(st.get("ids", []), by_id)
            head = f"[{st['headline']}]({src[0]['link']})" if src else st["headline"]
            head = head.replace("|", "/")
            lines.append(f"| {n} | {_badge(st)} | {head} | {st['theme']} | {_subscores(st)} |")
        lines.append("")
    for section in _ordered_sections(digest):
        lines += [f"## {section['theme']}", ""]
        for story in section.get("stories", []):
            lines.append(f"**{_badge(story)} — {story['headline']}**  ")
            lines.append(f"<sub>{_subscores(story)}</sub>")
            for b in story.get("bullets", []):
                lines.append(f"- {b}")
            srcs = _sources(story.get("ids", []), by_id)
            if srcs:
                lines.append("  Sources: " + " · ".join(
                    f"[{s['organisation']}{(' ' + TYPE_ICON[s['type']]) if TYPE_ICON.get(s['type']) else ''}]({s['link']})"
                    for s in srcs))
            lines.append("")
    if not digest.get("sections"):
        lines.append("_No relevant new items today._")
    return "\n".join(lines)


def render_html(date, digest, by_id, stats) -> str:
    e = html.escape
    parts = [f"<h2>{e(TITLE)} — {date:%A %d %B %Y}</h2>",
             f"<p style='color:#666'>{stats['kept']} stories from {stats['collected']} new items "
             f"across {stats['sources']} sources.</p>"]
    if digest.get("top_lines"):
        parts.append("<h3>Top of the day</h3><ul>")
        for t in digest["top_lines"]:
            links = " ".join(f"<a href='{e(s['link'])}'>{e(s['organisation'])}</a>"
                             for s in _sources(t.get("ids", []), by_id)[:3])
            parts.append(f"<li><b>{e(t['text'])}</b> {links}</li>")
        parts.append("</ul>")
    if digest.get("ranking"):
        parts.append("<h3>Today's ranking</h3><table style='border-collapse:collapse;font-size:13px'>"
                     "<tr><th align='left'>#</th><th align='left'>Score</th><th align='left'>Story</th>"
                     "<th align='left'>Theme</th><th align='left'>U·E·V</th></tr>")
        for n, st in enumerate(digest["ranking"], 1):
            src = _sources(st.get("ids", []), by_id)
            head = (f"<a href='{e(src[0]['link'])}'>{e(st['headline'])}</a>" if src
                    else e(st["headline"]))
            parts.append(f"<tr><td>{n}</td><td>{e(_badge(st))}</td><td>{head}</td>"
                         f"<td>{e(st['theme'])}</td><td>{e(_subscores(st))}</td></tr>")
        parts.append("</table><p style='color:#666;font-size:12px'>Score 0–100 from "
                     "U = urgency, E = Europe relevance, V = value for business, strategy "
                     "and policy (each 1–5).</p>")
    for section in _ordered_sections(digest):
        parts.append(f"<h3>{e(section['theme'])}</h3>")
        for story in section.get("stories", []):
            parts.append(f"<p><b>{e(_badge(story))} — {e(story['headline'])}</b> "
                         f"<span style='color:#888;font-size:12px'>{e(_subscores(story))}</span></p><ul>")
            parts += [f"<li>{e(b)}</li>" for b in story.get("bullets", [])]
            srcs = _sources(story.get("ids", []), by_id)
            parts.append("</ul><p style='font-size:12px'>Sources: " + " · ".join(
                f"<a href='{e(s['link'])}'>{e(s['organisation'])}</a>" for s in srcs) + "</p>")
    return "<div style='font-family:Arial,sans-serif;max-width:720px'>" + "".join(parts) + "</div>"


EMAIL_WORD_LIMIT = 1300
MAX_SOURCES_PER_THEME = 6


def _full_briefing_url() -> str:
    repo = os.environ.get("GITHUB_REPOSITORY")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    return f"{server}/{repo}/blob/main/archive/latest.md" if repo else ""


def _words(text: str) -> int:
    return len(text.split())


def render_email(date, email, by_id):
    """Build the short email (plain text + HTML) and keep it within EMAIL_WORD_LIMIT words.
    Themes at the end are dropped whole if the limit would be exceeded."""
    e = html.escape
    url = _full_briefing_url()

    head_t = [f"{TITLE} — {date:%a %d %b %Y}", ""]
    head_h = [f"<h2 style='margin-bottom:4px'>{e(TITLE)} — {date:%a %d %b %Y}</h2>"]
    if email.get("top"):
        head_t += ["TOP 5 TODAY (score 0–100)"]
        head_h += ["<p style='margin:12px 0 4px'><b>Top 5 today</b> "
                   "<span style='color:#888;font-size:12px'>score 0–100</span></p><ol style='margin-top:0'>"]
        for t in email["top"]:
            src = _sources(t["ids"], by_id)[:1]
            link = f" <a href='{e(src[0]['link'])}'>{e(src[0]['organisation'])}</a>" if src else ""
            head_t.append(f"{len(head_t) - 2}. [{t['score']}] {t['text']}"
                          + (f" ({src[0]['organisation']}: {src[0]['link']})" if src else ""))
            head_h.append(f"<li>[{t['score']}] {e(t['text'])}{link}</li>")
        head_h.append("</ol>")
        head_t.append("")

    blocks = []   # one per theme: (theme, text lines, html, words)
    for th in email.get("themes", []):
        srcs, seen = [], set()
        for b in th["bullets"]:
            for sitem in _sources(b["ids"], by_id):
                if sitem["organisation"] not in seen:
                    seen.add(sitem["organisation"])
                    srcs.append(sitem)
        srcs = srcs[:MAX_SOURCES_PER_THEME]
        t_lines = [th["theme"].upper()] + [f"• {b['text']}" for b in th["bullets"]]
        if srcs:
            t_lines.append("Sources: " + " · ".join(f"{x['organisation']} ({x['link']})" for x in srcs))
        t_lines.append("")
        h = (f"<p style='margin:14px 0 2px'><b>{e(th['theme'])}</b></p><ul style='margin:0'>"
             + "".join(f"<li>{e(b['text'])}</li>" for b in th["bullets"]) + "</ul>")
        if srcs:
            h += ("<p style='margin:2px 0 0 0;font-size:12px;color:#666'>Sources: "
                  + " · ".join(f"<a href='{e(x['link'])}'>{e(x['organisation'])}</a>" for x in srcs)
                  + "</p>")
        visible = " ".join([th["theme"]] + [b["text"] for b in th["bullets"]]
                           + ["Sources:"] + [x["organisation"] for x in srcs])
        blocks.append((th["theme"], t_lines, h, _words(visible)))

    foot_t = [f"Full briefing, ranking and all stories: {url}" if url else
              "Full briefing: archive/latest.md in your repository"]
    foot_h = [f"<p style='font-size:12px;color:#666;margin-top:16px'>"
              + (f"<a href='{e(url)}'>Full briefing</a>" if url else "Full briefing in archive/latest.md")
              + " — ranking table and all stories.</p>"]

    # words the reader sees in the header and footer (URLs are links, not words)
    base = _words(f"{TITLE} — {date:%a %d %b %Y} Top 5 today score 0–100 Full briefing "
                  "— ranking table and all stories.")
    for t in email.get("top", []):
        src = _sources(t["ids"], by_id)[:1]
        base += _words(t["text"]) + 1 + (_words(src[0]["organisation"]) if src else 0)
    kept, used, dropped = [], base, []
    for theme, t_lines, h, w in blocks:
        if used + w <= EMAIL_WORD_LIMIT - 25:   # room for the "Also in…" line
            kept.append((theme, t_lines, h))
            used += w
        else:
            dropped.append(theme)

    def build():
        f_t, f_h = list(foot_t), list(foot_h)
        if dropped:
            named = ", ".join(dropped[:5])
            more = "Also in the full briefing: " + named + (
                f" and {len(dropped) - 5} more themes" if len(dropped) > 5 else "")
            f_t.insert(0, more)
            f_h.insert(0, f"<p style='font-size:12px;color:#666'>{e(more)}</p>")
        t = "\n".join(head_t + [l for _, t_lines, _ in kept for l in t_lines] + f_t)
        b = ("<div style='font-family:Arial,sans-serif;max-width:640px;font-size:14px;line-height:1.45'>"
             + "".join(head_h) + "".join(h for _, _, h in kept) + "".join(f_h) + "</div>")
        return t, b

    # final check on the finished text (links don't count as words)
    def visible_words(t):
        return _words(re.sub(r"\(?https?://\S+\)?", "", t))

    text, body = build()
    while kept and visible_words(text) > EMAIL_WORD_LIMIT:
        dropped.insert(0, kept.pop()[0])
        text, body = build()
    used = visible_words(text)
    return text, body, used


def index_rows(date, digest, by_id):
    rows = []
    for section in _ordered_sections(digest):
        for story in section.get("stories", []):
            srcs = _sources(story.get("ids", []), by_id)
            tags = sorted({t for s in srcs for t in (s.get("tags") or [])})
            regions = sorted({s.get("region") for s in srcs if s.get("region")})
            rows.append([
                date.isoformat(), section["theme"], story.get("importance", ""),
                story["headline"], " | ".join(story.get("bullets", [])),
                "; ".join(dict.fromkeys(s["organisation"] for s in srcs)),
                "\n".join(s["link"] for s in srcs),
                ", ".join(regions), ", ".join(tags),
                ", ".join(sorted({s["type"] for s in srcs})),
                story.get("score", ""),
                *[(story.get("scores") or {}).get(k, "") for k in RANK_LABELS],
            ])
    return rows


INDEX_HEADER = ["Date", "Theme", "Importance", "Headline", "Summary", "Organisations",
                "Links", "Regions", "Tags", "Content types", "Score (0-100)",
                *RANK_LABELS.values()]


def _parse_key(text: str) -> dict:
    """Read the service-account key, tolerating stray characters and curly quotes
    that sneak in when the file is copied through a text editor."""
    text = text.replace("“", '"').replace("”", '"').replace(" ", " ")
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("GOOGLE_SERVICE_ACCOUNT_JSON does not contain a JSON key "
                         "(it should start with { and end with })")
    key = json.loads(text[start:end + 1])
    if key.get("type") != "service_account":
        raise ValueError("GOOGLE_SERVICE_ACCOUNT_JSON is JSON but not a service-account key")
    return key


def append_to_sheet(rows):
    sheet_id = os.environ.get("INDEX_SHEET_ID")
    creds = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
    if not (sheet_id and creds and rows):
        print("[publish] Google Sheet not configured or nothing to add — skipped")
        return
    import gspread
    gc = gspread.service_account_from_dict(_parse_key(creds))
    ws = gc.open_by_key(sheet_id).sheet1
    if ws.row_values(1) != INDEX_HEADER:   # new sheet, or columns added in an update
        ws.update(range_name="A1", values=[INDEX_HEADER])
    ws.append_rows(rows, value_input_option="RAW")
    print(f"[publish] added {len(rows)} rows to the Index Sheet")


def send_email(date, html_body, md_body):
    user, pwd, to = (os.environ.get(k) for k in ("SMTP_USER", "SMTP_PASSWORD", "DIGEST_TO"))
    if not (user and pwd and to):
        print("[publish] email not configured — skipped")
        return
    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"{TITLE} — {date:%d %b %Y}"
    msg["From"], msg["To"] = user, to
    msg.attach(MIMEText(md_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    with smtplib.SMTP_SSL(os.environ.get("SMTP_HOST", "smtp.gmail.com"), 465) as s:
        s.login(user, pwd)
        s.sendmail(user, [a.strip() for a in to.split(",")], msg.as_string())
    print(f"[publish] emailed briefing to {to}")


def run(raw: dict, result: dict):
    date = today()
    by_id = {i["id"]: i for i in result["items"]}
    stats = {"collected": len(raw["items"]), "sources": raw["sources"],
             "kept": sum(len(s.get("stories", [])) for s in result["digest"].get("sections", []))}

    write_json(archive_file("processed", date, "json.gz"),
               {"date": date.isoformat(), "stats": stats, "digest": result["digest"],
                "items": result["items"]})
    md = render_markdown(date, result["digest"], by_id, stats)
    archive_file("digests", date, "md").write_text(md, encoding="utf-8")
    (ARCHIVE / "latest.md").write_text(md, encoding="utf-8")
    print(f"[publish] digest written ({stats['kept']} stories)")

    # the short email edition (max 500 words) — also kept in the archive
    email_text, email_html, words = render_email(date, result["digest"].get("email", {}), by_id)
    archive_file("email", date, "txt").write_text(email_text, encoding="utf-8")
    print(f"[publish] email edition: about {words} words")

    # Delivery steps must never lose the archive, so failures are reported, not fatal.
    for step in (lambda: append_to_sheet(index_rows(date, result["digest"], by_id)),
                 lambda: send_email(date, email_html, email_text)):
        try:
            step()
        except Exception as exc:
            print(f"[publish] WARNING: {type(exc).__name__}: {exc}")
