"""Replay history through the engine and report the results."""

from collections import Counter
from datetime import datetime, timezone

from .config import Config
from .engine import Engine, State, Trade
from .feeds import Bar
from .strategy import Signal, signal_at

Timeline = list[tuple[int, dict[str, Bar], dict[str, Signal | None]]]


def build_timeline(history: dict[str, list[Bar]], cfg: Config) -> Timeline:
    merged: dict[int, tuple[dict, dict]] = {}
    for symbol, bars in history.items():
        for i, bar in enumerate(bars):
            row = merged.setdefault(bar.ts, ({}, {}))
            row[0][symbol] = bar
            row[1][symbol] = signal_at(bars, i, cfg)
    return [(ts, *merged[ts]) for ts in sorted(merged)]


def replay(timeline: Timeline, cfg: Config, account_limits: bool) -> State:
    engine = Engine(cfg, account_limits=account_limits)
    for ts, bars, signals in timeline:
        engine.step(ts, bars, signals)
        if engine.state.outcome:
            break
    return engine.state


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


def report(history: dict[str, list[Bar]], cfg: Config) -> str:
    timeline = build_timeline(history, cfg)
    first, last = timeline[0][0], timeline[-1][0]

    def date(ts: float) -> str:
        return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()

    trades = replay(timeline, cfg, account_limits=False).trades
    middle = (first + last) / 2
    lines = [
        f"{cfg.strategy} on {', '.join(history)}: {date(first)} to {date(last)}",
        "",
        "Trading rules only (account limits and target ignored)",
        f"  all          {summary(trades)}",
        f"  first half   {summary([t for t in trades if t.opened_ts < middle])}",
        f"  second half  {summary([t for t in trades if t.opened_ts >= middle])}",
    ]
    lines += [
        f"  {symbol:<12} {summary([t for t in trades if t.symbol == symbol])}"
        for symbol in history
    ]
    reasons = Counter(t.reason for t in trades)
    lines += [
        f"  exits: {', '.join(f'{k} {v}' for k, v in reasons.most_common()) or 'none'}",
        f"  total trading costs: ${sum(t.costs for t in trades):.2f}",
        "",
        (
            f"Account challenge (+{cfg.target_pct:g}% target, -{cfg.max_drawdown_pct:g}%"
            f" overall, -{cfg.daily_loss_pct:g}% daily), restarted every 7 days"
        ),
    ]
    outcomes: Counter[str] = Counter()
    start = first
    while start < last:
        index = next(i for i, row in enumerate(timeline) if row[0] >= start)
        state = replay(timeline[index:], cfg, account_limits=True)
        floor = cfg.start_balance * (1 - cfg.max_drawdown_pct / 100)
        if state.outcome:
            outcomes[state.outcome] += 1
        elif state.balance - floor <= cfg.risk_per_trade:
            outcomes["stalled (no room left for a full-risk trade)"] += 1
        else:
            outcomes["still running when the data ended"] += 1
        start += 7 * 86400
    total = sum(outcomes.values())
    lines += [f"  {k}: {v} of {total} starts" for k, v in outcomes.most_common()]
    return "\n".join(lines)
