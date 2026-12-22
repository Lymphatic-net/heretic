"""Settings. Every default can be overridden in a JSON file."""

import json
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class Config:
    symbols: list[str] = field(default_factory=lambda: ["APT-USD", "PAXG-USD"])
    interval_minutes: int = 60

    # Account
    start_balance: float = 5000.0
    target_pct: float = 10.0
    max_drawdown_pct: float = 6.0  # fixed floor, measured from start_balance
    daily_loss_pct: float = 3.0  # measured from the balance at the day's start
    leverage: float = 3.0
    day_timezone: str = "UTC"

    # Risk rules
    risk_per_trade: float = 35.0
    reward_ratio: float = 2.0
    max_open_risk: float = 70.0
    max_losses_per_day: int = 2
    no_entry_last_hours: float = 4.0  # leave a trade time to work before day's end

    # Costs, charged on both entry and exit
    fee_pct: float = 0.02
    slippage_pct: float = 0.05

    # Strategy
    strategy: str = "breakout"
    breakout_bars: int = 20
    trend_bars: int = 100
    stop_bars: int = 10
    min_stop_pct: float = 0.4

    # Optional: tickets are POSTed here as plain text (e.g. an ntfy.sh topic)
    notify_url: str = ""

    def __post_init__(self) -> None:
        for name in (
            "start_balance",
            "risk_per_trade",
            "reward_ratio",
            "leverage",
            "min_stop_pct",
            "max_losses_per_day",
            "breakout_bars",
            "trend_bars",
            "stop_bars",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be greater than 0")
        if self.interval_minutes not in (5, 15, 60):
            raise ValueError("interval_minutes must be 5, 15 or 60")
        if not self.symbols:
            raise ValueError("symbols must not be empty")


def load(path: str | None) -> Config:
    if path is None:
        return Config()
    data = json.loads(Path(path).read_text())
    unknown = set(data) - {f.name for f in fields(Config)}
    if unknown:
        raise ValueError(f"Unknown settings in {path}: {', '.join(sorted(unknown))}")
    return Config(**data)
