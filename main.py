"""Run the full pipeline: collect -> sleuth -> brief -> archive.

Without an ANTHROPIC_API_KEY it stops after collecting, which is handy for a first
test of which feeds work (see archive/feed_status.csv).
"""
import os

from pipeline import collect, publish, sleuth


def main():
    raw = collect.run()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("[main] No ANTHROPIC_API_KEY set — collected raw items only.")
        return
    result = sleuth.run(raw)
    publish.run(raw, result)


if __name__ == "__main__":
    main()
