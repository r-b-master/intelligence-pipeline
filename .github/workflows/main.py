"""Run the full pipeline: collect -> sleuth -> brief -> archive.

Without an ANTHROPIC_API_KEY it stops after collecting, which is handy for a first
test of which feeds work (see archive/feed_status.csv).
"""
import os

from pipeline import collect, publish, sleuth
from pipeline.common import archive_file, today


def main():
    # The schedule has a backup run later in the morning. If today's briefing was
    # already sent by the first run, the backup stops here.
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule" and \
            archive_file("email", today(), "txt").exists():
        print("[main] Today's briefing was already sent — nothing to do.")
        return
    raw = collect.run()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("[main] No ANTHROPIC_API_KEY set — collected raw items only.")
        return
    result = sleuth.run(raw)
    publish.run(raw, result)


if __name__ == "__main__":
    main()
