"""The entry rule: a break of the previous day's range, with the daily trend.

After each closed hour the rule says which price level would trigger an entry
during the next hour, and where the stop would go. The engine applies size,
target and every other limit when the level trades.
"""

from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from .config import Config
from .feeds import HOUR, Bar


@dataclass(frozen=True)
class Signal:
    side: int  # 1 = long, -1 = short
    level: float  # enter when price trades beyond this
    stop: float


@lru_cache(maxsize=100_000)
def local_time(ts: int, timezone: str) -> datetime:
    return datetime.fromtimestamp(ts, ZoneInfo(timezone))


def signals(bars: list[Bar], cfg: Config) -> list[Signal | None]:
    """result[i] applies to the hour after bars[i] and uses only bars[: i + 1]."""
    result: list[Signal | None] = []
    recent: deque[Bar] = deque(maxlen=cfg.stop_bars)
    closes: deque[float] = deque(maxlen=cfg.trend_days)  # finished days
    current: date | None = None
    high = low = close = 0.0
    previous: tuple[date, float, float, float] | None = None

    for bar in bars:
        day = local_time(bar.ts, cfg.day_timezone).date()
        if day != current:
            current, high, low = day, bar.high, bar.low
        high, low, close = max(high, bar.high), min(low, bar.low), bar.close
        recent.append(bar)
        next_day = local_time(bar.ts + HOUR, cfg.day_timezone).date()
        if next_day != day:
            closes.append(close)
            previous = (day, high, low, close)

        signal = None
        if (
            previous
            and previous[0] == next_day - timedelta(days=1)
            and len(closes) == cfg.trend_days
            and len(recent) == cfg.stop_bars
        ):
            average = sum(closes) / len(closes)
            if previous[3] > average:
                signal = Signal(1, previous[1], min(b.low for b in recent))
            elif previous[3] < average:
                signal = Signal(-1, previous[2], max(b.high for b in recent))
        result.append(signal)
    return result
