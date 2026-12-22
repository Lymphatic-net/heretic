"""Entry rules. A rule sees closed bars only and returns a side and a stop.

To add your own: write a function with the same signature as `breakout`, add it
to STRATEGIES, and set `strategy` in the config. Size, take-profit and every
account rule are applied by the engine.
"""

from dataclasses import dataclass

from .config import Config
from .feeds import Bar


@dataclass(frozen=True)
class Signal:
    side: int  # 1 = long, -1 = short
    stop: float


def breakout(bars: list[Bar], cfg: Config) -> Signal | None:
    """Close beyond the prior N-bar range, in the direction of the trend.

    The stop goes at the recent swing low (long) or swing high (short).
    """
    if len(bars) < max(cfg.trend_bars, cfg.breakout_bars + 1, cfg.stop_bars):
        return None
    close = bars[-1].close
    average = sum(b.close for b in bars[-cfg.trend_bars :]) / cfg.trend_bars
    prior = bars[-cfg.breakout_bars - 1 : -1]
    recent = bars[-cfg.stop_bars :]
    if close > max(b.high for b in prior) and close > average:
        return Signal(1, min(b.low for b in recent))
    if close < min(b.low for b in prior) and close < average:
        return Signal(-1, max(b.high for b in recent))
    return None


STRATEGIES = {"breakout": breakout}


def signal_at(bars: list[Bar], index: int, cfg: Config) -> Signal | None:
    """The signal at the close of bars[index], blind to anything later."""
    window = max(cfg.trend_bars, cfg.breakout_bars + 1, cfg.stop_bars, 300)
    return STRATEGIES[cfg.strategy](bars[max(0, index + 1 - window) : index + 1], cfg)
