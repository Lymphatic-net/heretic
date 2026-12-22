"""Replay history through the engine and report the results."""

from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone

from .config import Config
from .engine import Engine, State, Trade
from .feeds import Bar
from .strategy import Signal, signals

Timeline = list[tuple[int, dict[str, Bar], dict[str, Signal | None]]]


def never(symbol: str, ts: int) -> bool:
    return False


def build_timeline(history: dict[str, list[Bar]], cfg: Config) -> Timeline:
    merged: dict[int, tuple[dict, dict]] = {}
    for symbol in cfg.symbols:
        bars = history[symbol]
        for bar, signal in zip(bars, signals(bars, cfg), strict=True):
            row = merged.setdefault(bar.ts, ({}, {}))
            row[0][symbol] = bar
            row[1][symbol] = signal
    return [(ts, *merged[ts]) for ts in sorted(merged)]


def replay(
    timeline: Timeline,
    cfg: Config,
    account_limits: bool,
    start: int = 0,
    blocked: Callable[[str, int], bool] = never,
) -> tuple[State, int]:
    """Run from index `start`; return the final state and the next index."""
    engine = Engine(cfg, account_limits=account_limits, blocked=blocked)
    for i in range(start, len(timeline)):
        engine.step(*timeline[i])
        if engine.state.outcome:
            return engine.state, i + 1
    return engine.state, len(timeline)


def summary(trades: list[Trade]) -> str:
    if not trades:
        return "no trades"
    wins = [t.pnl for t in trades if t.pnl > 0]
    losses = [-t.pnl for t in trades if t.pnl <= 0]
    peak = total = drawdown = 0.0
    for trade in trades:
        total += trade.pnl
        peak = max(peak, total)
        drawdown = max(drawdown, peak - total)
    factor = f"{sum(wins) / sum(losses):.2f}" if sum(losses) else "n/a"
    return (
        f"{len(trades):4d} trades | won {len(wins) / len(trades):4.0%} | "
        f"net ${total:+9.2f} | per trade ${total / len(trades):+6.2f} | "
        f"profit factor {factor} | max drawdown ${drawdown:.2f}"
    )


def back_to_back(timeline: Timeline, cfg: Config) -> list[str]:
    """Outcomes of evaluations taken one after another."""
    results, index = [], 0
    while index < len(timeline):
        state, index = replay(timeline, cfg, True, index)
        results.append(state.outcome or "unfinished")
    return results


def report(history: dict[str, list[Bar]], cfg: Config) -> str:
    timeline = build_timeline(history, cfg)

    def when(ts: float, pattern: str = "%Y-%m-%d") -> str:
        return datetime.fromtimestamp(ts, timezone.utc).strftime(pattern)

    trades = replay(timeline, cfg, False)[0].trades
    groups = {"all": trades}
    for trade in trades:
        groups.setdefault(when(trade.opened_ts, "%Y"), []).append(trade)
    for symbol in cfg.symbols:
        groups[symbol] = [t for t in trades if t.symbol == symbol]
    reasons = Counter(t.reason for t in trades)
    lines = [
        f"{when(timeline[0][0])} to {when(timeline[-1][0])}, news rule not applied",
        "",
        "Trading rules only (account limits and target ignored)",
        *(f"  {name:<9} {summary(group)}" for name, group in groups.items()),
        f"  exits: {', '.join(f'{k} {v}' for k, v in reasons.most_common()) or 'none'}",
        f"  total trading costs: ${sum(t.costs for t in trades):.2f}",
        "",
        (
            f"Evaluations (+{cfg.target_pct:g}% target, -{cfg.max_drawdown_pct:g}%"
            f" overall, -{cfg.daily_loss_pct:g}% daily)"
        ),
    ]
    rolling: Counter[str] = Counter()
    for start in range(0, len(timeline), 7 * 24):
        rolling[replay(timeline, cfg, True, start)[0].outcome or "unfinished"] += 1
    for title, counts in (
        ("one after another", Counter(back_to_back(timeline, cfg))),
        ("started every week (overlapping)", rolling),
    ):
        detail = ", ".join(f"{k} {v}" for k, v in counts.most_common())
        lines.append(f"  {title}: {detail}")
    return "\n".join(lines)
