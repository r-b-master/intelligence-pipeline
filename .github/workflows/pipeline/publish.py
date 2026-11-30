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
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from .common import ARCHIVE, THEMES, archive_file, today, write_json

TYPE_ICON = {"pdf": "📄", "video": "🎥", "podcast": "🎧", "article": ""}
STARS = {5: "🔴", 4: "🟠", 3: "🟡", 2: "⚪", 1: "⚪"}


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
    lines = [f"# Daily briefing — {date:%A %d %B %Y}", "",
             f"_{stats['kept']} stories from {stats['collected']} new items "
             f"across {stats['sources']} sources._", ""]
    if digest.get("top_lines"):
        lines += ["## Top of the day", ""]
        for t in digest["top_lines"]:
            links = " ".join(f"[{s['organisation']}]({s['link']})"
                             for s in _sources(t.get("ids", []), by_id)[:3])
            lines.append(f"- **{t['text']}** {links}")
        lines.append("")
    for section in _ordered_sections(digest):
        lines += [f"## {section['theme']}", ""]
        for story in section.get("stories", []):
            icon = STARS.get(story.get("importance", 2), "")
            lines.append(f"**{icon} {story['headline']}**")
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
    parts = [f"<h2>Daily briefing — {date:%A %d %B %Y}</h2>",
             f"<p style='color:#666'>{stats['kept']} stories from {stats['collected']} new items "
             f"across {stats['sources']} sources.</p>"]
    if digest.get("top_lines"):
        parts.append("<h3>Top of the day</h3><ul>")
        for t in digest["top_lines"]:
            links = " ".join(f"<a href='{e(s['link'])}'>{e(s['organisation'])}</a>"
                             for s in _sources(t.get("ids", []), by_id)[:3])
            parts.append(f"<li><b>{e(t['text'])}</b> {links}</li>")
        parts.append("</ul>")
    for section in _ordered_sections(digest):
        parts.append(f"<h3>{e(section['theme'])}</h3>")
        for story in section.get("stories", []):
            parts.append(f"<p><b>{STARS.get(story.get('importance', 2), '')} {e(story['headline'])}</b></p><ul>")
            parts += [f"<li>{e(b)}</li>" for b in story.get("bullets", [])]
            srcs = _sources(story.get("ids", []), by_id)
            parts.append("</ul><p style='font-size:12px'>Sources: " + " · ".join(
                f"<a href='{e(s['link'])}'>{e(s['organisation'])}</a>" for s in srcs) + "</p>")
    return "<div style='font-family:Arial,sans-serif;max-width:720px'>" + "".join(parts) + "</div>"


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
            ])
    return rows


INDEX_HEADER = ["Date", "Theme", "Importance", "Headline", "Summary", "Organisations",
                "Links", "Regions", "Tags", "Content types"]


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
    if not ws.row_values(1):
        ws.append_row(INDEX_HEADER)
    ws.append_rows(rows, value_input_option="RAW")
    print(f"[publish] added {len(rows)} rows to the Index Sheet")


def send_email(date, html_body, md_body):
    user, pwd, to = (os.environ.get(k) for k in ("SMTP_USER", "SMTP_PASSWORD", "DIGEST_TO"))
    if not (user and pwd and to):
        print("[publish] email not configured — skipped")
        return
    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Daily briefing — {date:%d %b %Y}"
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

    # Delivery steps must never lose the archive, so failures are reported, not fatal.
    for step in (lambda: append_to_sheet(index_rows(date, result["digest"], by_id)),
                 lambda: send_email(date, render_html(date, result["digest"], by_id, stats), md)):
        try:
            step()
        except Exception as exc:
            print(f"[publish] WARNING: {type(exc).__name__}: {exc}")
