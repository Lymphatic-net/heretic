"""High-impact news times, used to block entries just before releases."""

import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import Config
from .feeds import HOUR, fetch

URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CENTRAL_BANK_WORDS = ("FOMC", "Fed ", "Federal Funds")


@dataclass(frozen=True)
class Event:
    ts: int
    title: str
    gold_only: bool  # Fed and ECB events; US data applies to everything


def parse(rows: list[dict]) -> list[Event]:
    events = []
    for row in rows:
        if row["impact"] != "High":
            continue
        ts = int(datetime.fromisoformat(row["date"]).timestamp())
        title = row["title"]
        if row["country"] == "USD":
            events.append(Event(ts, title, any(w in title for w in CENTRAL_BANK_WORDS)))
        elif row["country"] == "EUR" and (
            "ECB" in title or "Refinancing" in title or "Monetary Policy" in title
        ):
            events.append(Event(ts, title, True))
    return events


class Calendar:
    """This week's events, refreshed every six hours."""

    def __init__(self, cfg: Config, cache: Path) -> None:
        self.cfg = cfg
        self.cache = cache
        self.events: list[Event] = []
        self.available = False
        self.next_try = 0.0

    def refresh(self) -> None:
        now = time.time()
        if now < self.next_try:
            return
        try:
            if not self.cache.exists() or now - self.cache.stat().st_mtime > 6 * HOUR:
                raw = fetch(URL)
                parse(json.loads(raw))  # never cache something unreadable
                self.cache.parent.mkdir(parents=True, exist_ok=True)
                self.cache.write_bytes(raw)
            self.events = parse(json.loads(self.cache.read_text()))
            self.available = True
            self.next_try = self.cache.stat().st_mtime + 6 * HOUR + 1
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.available = False
            self.next_try = now + 15 * 60
            print(f"News calendar unavailable: {error}", flush=True)

    def blocks(self, symbol: str, ts: int) -> bool:
        """Whether the hour starting at ts overlaps a pre-news window."""
        window = self.cfg.news_minutes * 60
        gold = self.cfg.is_gold(symbol)
        return any(
            ts < event.ts and event.ts - window < ts + HOUR
            for event in self.events
            if gold or not event.gold_only
        )
