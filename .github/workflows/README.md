# Intelligence Pipeline

A daily briefing on international affairs and on Europe's consultancies, advisers and
investors, built from ~426 organisations in 19 themes.

**Collect → Sleuth → Brief → Archive**, every morning, automatically, on GitHub Actions.

## Where to find things

| What | Where |
|---|---|
| Today's full briefing (headlines, ranking, all stories) | `archive/latest.md` |
| The email edition (max 1,300 words) | `archive/email/YYYY/MM/YYYY-MM-DD.txt` |
| Every past briefing | `archive/digests/YYYY/MM/YYYY-MM-DD.md` |
| Everything collected (raw, unfiltered, compressed) | `archive/raw/YYYY/MM/YYYY-MM-DD.json.gz` |
| Every item with AI tags, scores, duplicates (compressed) | `archive/processed/YYYY/MM/YYYY-MM-DD.json.gz` |
| Which sources work / have no feed / fail | `archive/feed_status.csv` |
| Searchable index of all stories | your Google Sheet "Intelligence Index" |

## What you can edit

- `config/feeds.csv` — the organisations. Add a row to follow a new one. If you know a
  feed URL, paste it in `feed_url`; otherwise leave it empty and the script finds it.
  Put `core` in the `priority` column for sources that should win ties in the digest.
  `news_fallback` per row (e.g. `no_feed`) overrides settings.json for that source.
  `feed_url` can hold several feeds separated by `|`. `news_query` overrides the Google
  News search for an organisation (e.g. `"OHCHR" OR "UN human rights office"`).
- `config/settings.json` — `news_fallback`: `"on_error"` follows a source through Google
  News only when its own site or feed fails; `"no_feed"` also does so for every source
  without a feed (instead of scraping); `false` never.
- `config/interests.md` — what you care about and what counts as irrelevant. The AI
  reads this every run, so changing it changes what gets kept.
- `config/ranking.md` — how stories are ranked (urgency, Europe relevance, professional
  value). The weights of the three criteria are `RANK_WEIGHTS` in `pipeline/common.py`.
- `.github/workflows/daily.yml` — the time it runs (the `cron` line, in UTC).

## Secrets (Settings → Secrets and variables → Actions)

| Name | Required | What |
|---|---|---|
| `ANTHROPIC_API_KEY` | yes | from console.anthropic.com |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | for the Sheet | full content of the service-account JSON key |
| `INDEX_SHEET_ID` | for the Sheet | the ID from the Sheet's URL |
| `SMTP_USER` | for email | your Gmail address |
| `SMTP_PASSWORD` | for email | a Gmail **app password** (not your normal password) |
| `DIGEST_TO` | for email | where to send it (comma-separate several addresses) |

Without `ANTHROPIC_API_KEY` the run only collects — a cheap way to test the feeds first.

## How it works

1. **Collect** (`pipeline/collect.py`) — reads each organisation's RSS/Atom feed,
   auto-discovering it on first run. Sites without a feed are scraped for new article
   links (the first scrape only records a baseline). Items already seen are skipped.
2. **Sleuth** (`pipeline/sleuth.py`) — a fast model screens every item against
   `interests.md`: keep or drop, importance 1–5, theme, region, tags, duplicates.
3. **Brief** — a stronger model writes each theme's section separately (max 5 stories per
   theme, merged across sources, 1–2 bullets each), then picks the top lines of the day.
   Every story gets a 0–100 score from three 1–5 criteria; the briefing opens with a
   Top 10 ranking and each theme is ordered by score.
   Links are attached by the code from the original feeds, never written by the AI.
4. **Archive** (`pipeline/publish.py`) — saves all files above, adds one row per story
   to the Google Sheet, and emails a short edition: Top 5 plus bullet summaries per main
   theme with sources linked below, capped at 1,300 words (`EMAIL_WORD_LIMIT`). Themes that
   don't fit are named at the bottom, with a link to the full briefing.

Paywalled sites (FT, The Economist, Handelsblatt…) only provide headlines and teasers.

.json.gz files are compressed JSON: open them with any unzip tool, or in Python with
`gzip.open(path, 'rt')`.
