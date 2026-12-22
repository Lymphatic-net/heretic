"""Simulated account and risk rules, shared by backtest and paper trading."""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from .config import Config
from .feeds import HOUR, Bar
from .strategy import Signal, local_time


@dataclass
class Position:
    symbol: str
    side: int
    qty: float
    entry: float
    stop: float
    target: float
    opened_ts: int  # start of the entry hour
    worst: float  # most adverse price in the latest bar


@dataclass
class Trade:
    symbol: str
    side: str
    qty: float
    entry: float
    exit: float
    stop: float
    target: float
    opened_ts: int
    closed_ts: int
    reason: str
    pnl: float
    costs: float


@dataclass
class State:
    balance: float
    day: str = ""
    day_start_balance: float = 0.0
    losses_today: int = 0
    entries_today: dict[str, int] = field(default_factory=dict)
    outcome: str = ""  # "", "target", or the limit that ended the account
    outcome_ts: int = 0
    signals: dict[str, Signal] = field(default_factory=dict)
    signals_ts: int = 0  # the hour the signals apply to
    positions: dict[str, Position] = field(default_factory=dict)
    trades: list[Trade] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "State":
        data = dict(data)
        data["signals"] = {k: Signal(**v) for k, v in data["signals"].items()}
        data["positions"] = {k: Position(**v) for k, v in data["positions"].items()}
        data["trades"] = [Trade(**t) for t in data["trades"]]
        return cls(**data)


class Engine:
    def __init__(
        self,
        cfg: Config,
        state: State | None = None,
        account_limits: bool = True,
        blocked: Callable[[str, int], bool] = lambda symbol, ts: False,
    ) -> None:
        self.cfg = cfg
        self.state = state or State(balance=cfg.start_balance)
        self.account_limits = account_limits
        self.blocked = blocked
        self.cost_rate = (cfg.fee_pct + cfg.slippage_pct) / 100

    def _day(self, ts: int) -> str:
        return local_time(ts, self.cfg.day_timezone).date().isoformat()

    def _roll_day(self, ts: int) -> None:
        state, day = self.state, self._day(ts)
        if day != state.day:
            state.day = day
            state.day_start_balance = state.balance
            state.losses_today = 0
            state.entries_today = {}

    def open_risk(self) -> float:
        """Loss if every stop is hit, before costs."""
        return sum(p.qty * abs(p.entry - p.stop) for p in self.state.positions.values())

    def _costs(self, qty: float, entry: float, exit_: float) -> float:
        return qty * (entry + exit_) * self.cost_rate

    def floors(self) -> tuple[float, float]:
        """Equity levels for the daily and overall loss limits."""
        return (
            self.state.day_start_balance * (1 - self.cfg.daily_loss_pct / 100),
            self.cfg.start_balance * (1 - self.cfg.max_drawdown_pct / 100),
        )

    def try_enter(self, symbol: str, bar: Bar) -> Position | str | None:
        """Enter if this hour's bar has traded beyond the signal level.

        Returns the position, the rule that forbade it, or None if the level
        has not traded. A level is used at most once per hour.
        """
        state = self.state
        signal = state.signals.get(symbol)
        if signal is None or bar.ts != state.signals_ts or symbol in state.positions:
            return None
        reached = bar.high if signal.side == 1 else bar.low
        if signal.side * (reached - signal.level) <= 0:
            return None
        del state.signals[symbol]
        self._roll_day(bar.ts)
        # If the hour opened beyond the level, the open was the first price.
        entry = (max if signal.side == 1 else min)(bar.open, signal.level)
        planned = self._plan(symbol, signal, entry, bar.ts)
        if isinstance(planned, Position):
            state.positions[symbol] = planned
            state.entries_today[symbol] = state.entries_today.get(symbol, 0) + 1
        return planned

    def _plan(
        self, symbol: str, signal: Signal, entry: float, ts: int
    ) -> Position | str:
        cfg, state = self.cfg, self.state
        gold = cfg.is_gold(symbol)
        if state.outcome:
            return "account finished"
        if state.losses_today >= cfg.max_losses_per_day:
            return "daily stop"
        if 0 < cfg.max_entries_per_symbol <= state.entries_today.get(symbol, 0):
            return "already traded today"
        if gold:
            hour = local_time(ts, cfg.gold_timezone).hour
            if not cfg.gold_hours[0] <= hour < cfg.gold_hours[1]:
                return "outside gold hours"
        if self.blocked(symbol, ts):
            return "news"
        distance = signal.side * (entry - signal.stop)
        if (
            distance
            < entry * (cfg.gold_min_stop_pct if gold else cfg.min_stop_pct) / 100
        ):
            return "stop too tight"
        qty = cfg.risk_per_trade / distance
        if self.open_risk() + cfg.risk_per_trade > cfg.max_open_risk + 0.01:
            return "open risk cap"

        def leverage(name: str) -> float:
            return cfg.gold_leverage if cfg.is_gold(name) else cfg.leverage

        margin = sum(
            p.qty * p.entry / leverage(p.symbol) for p in state.positions.values()
        )
        qty = min(qty, (state.balance - margin) * leverage(symbol) / entry)
        if qty * distance < cfg.risk_per_trade / 2:
            return "not enough margin"
        if self.account_limits:
            worst = qty * distance + self._costs(qty, entry, signal.stop)
            for p in state.positions.values():
                worst += p.qty * abs(p.entry - p.stop)
                worst += self._costs(p.qty, p.entry, p.stop)
            if state.balance - worst <= max(self.floors()):
                return "too close to a loss limit"
        target = entry + signal.side * cfg.reward_ratio * distance
        return Position(symbol, signal.side, qty, entry, signal.stop, target, ts, entry)

    def step(
        self, ts: int, bars: dict[str, Bar], signals: dict[str, Signal | None]
    ) -> dict[str, Position | str]:
        """Process one closed hour; `signals` apply to the next one."""
        state = self.state
        self._roll_day(ts)
        for symbol, pos in list(state.positions.items()):
            # Only possible if the bar that ended the entry day was missing.
            if symbol in bars and self._day(pos.opened_ts) != state.day:
                self._close(symbol, bars[symbol].open, ts, "day end")

        end = ts + HOUR
        last_bar = self._day(end) != state.day
        attempts: dict[str, Position | str] = {}
        for symbol, bar in bars.items():
            attempt = self.try_enter(symbol, bar)
            if attempt is not None:
                attempts[symbol] = attempt
            self._exits(symbol, bar)
            if last_bar and symbol in state.positions:
                self._close(symbol, bar.close, end, "day end")
        self._check_outcome(end)
        state.signals = {s: signal for s, signal in signals.items() if signal}
        state.signals_ts = end
        return attempts

    def _exits(self, symbol: str, bar: Bar) -> None:
        pos = self.state.positions.get(symbol)
        if pos is None:
            return
        long = pos.side == 1
        adverse, favourable = (bar.low, bar.high) if long else (bar.high, bar.low)
        pos.worst = adverse
        # If one bar touches both levels, assume the stop came first. In the
        # entry hour this also assumes the adverse price came after the entry.
        if pos.side * (adverse - pos.stop) <= 0:
            price = pos.stop
            if bar.ts != pos.opened_ts:  # a gap fills at the open, which is worse
                price = min(price, bar.open) if long else max(price, bar.open)
            self._close(symbol, price, bar.ts + HOUR, "stop")
        elif pos.side * (favourable - pos.target) >= 0:
            self._close(symbol, pos.target, bar.ts + HOUR, "target")

    def _close(self, symbol: str, price: float, ts: int, reason: str) -> None:
        pos = self.state.positions.pop(symbol)
        costs = self._costs(pos.qty, pos.entry, price)
        pnl = pos.side * pos.qty * (price - pos.entry) - costs
        self.state.balance += pnl
        if pnl < 0:
            self.state.losses_today += 1
        self.state.trades.append(
            Trade(
                symbol,
                "long" if pos.side == 1 else "short",
                pos.qty,
                pos.entry,
                price,
                pos.stop,
                pos.target,
                pos.opened_ts,
                ts,
                reason,
                pnl,
                costs,
            )
        )

    def _check_outcome(self, ts: int) -> None:
        state, cfg = self.state, self.cfg
        if not self.account_limits or state.outcome:
            return
        worst_equity = state.balance + sum(
            p.side * p.qty * (p.worst - p.entry) for p in state.positions.values()
        )
        daily, overall = self.floors()
        if worst_equity <= overall:
            state.outcome = "drawdown limit"
        elif worst_equity <= daily:
            state.outcome = "daily loss limit"
        elif not state.positions:
            if state.balance >= cfg.start_balance * (1 + cfg.target_pct / 100):
                state.outcome = "target"
            elif state.balance - overall <= cfg.risk_per_trade:
                state.outcome = "no room left for a trade"
        if state.outcome:
            state.outcome_ts = ts
