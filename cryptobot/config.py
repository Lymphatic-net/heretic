"""Settings. Every default can be overridden in a JSON file."""

import json
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class Config:
    symbols: list[str] = field(
        default_factory=lambda: [
            "BTC-USD",
            "BNB-USD",
            "DOGE-USD",
            "TRX-USD",
            "SUI-USD",
            "PAXG-USD",
        ]
    )
    # Symbols that follow the gold rules (PAXG is a gold-backed token)
    gold_symbols: list[str] = field(default_factory=lambda: ["PAXG-USD"])

    # Account
    start_balance: float = 5000.0
    target_pct: float = 10.0
    max_drawdown_pct: float = 6.0  # fixed floor, measured from start_balance
    daily_loss_pct: float = 3.0  # measured from the balance at the day's start
    leverage: float = 3.0
    gold_leverage: float = 5.0
    day_timezone: str = "UTC"

    # Risk rules
    risk_per_trade: float = 35.0  # price risk; costs come on top
    reward_ratio: float = 2.0
    max_open_risk: float = 105.0
    max_losses_per_day: int = 2
    max_entries_per_symbol: int = 1  # per day; 0 = no limit

    # Entry rules
    trend_days: int = 20
    stop_bars: int = 20
    min_stop_pct: float = 0.7
    gold_min_stop_pct: float = 0.42
    gold_hours: list[int] = field(default_factory=lambda: [6, 14])
    gold_timezone: str = "America/Phoenix"
    news_minutes: int = 30

    # Costs, charged on both entry and exit
    fee_pct: float = 0.02
    slippage_pct: float = 0.05

    # Optional: tickets are POSTed here as plain text (e.g. an ntfy.sh topic)
    notify_url: str = ""

    def __post_init__(self) -> None:
        for name in (
            "start_balance",
            "risk_per_trade",
            "reward_ratio",
            "leverage",
            "gold_leverage",
            "min_stop_pct",
            "gold_min_stop_pct",
            "max_losses_per_day",
            "trend_days",
            "stop_bars",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be greater than 0")
        if self.trend_days > 25:
            raise ValueError("trend_days above 25 exceeds Kraken's 30-day history")
        if not self.symbols:
            raise ValueError("symbols must not be empty")

    def is_gold(self, symbol: str) -> bool:
        return symbol in self.gold_symbols


def load(path: str | None) -> Config:
    if path is None:
        return Config()
    data = json.loads(Path(path).read_text())
    unknown = set(data) - {f.name for f in fields(Config)}
    if unknown:
        raise ValueError(f"Unknown settings in {path}: {', '.join(sorted(unknown))}")
    return Config(**data)
