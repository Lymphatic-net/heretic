"""Simulated account and risk rules, shared by backtest and paper trading."""

from dataclasses import asdict, dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from .config import Config
from .feeds import Bar
from .strategy import Signal


@dataclass
class Order:
    """A planned entry. It fills at the open of the next bar."""

    symbol: str
    side: int
    qty: float
    ref_price: float
    stop: float
    target: float
    signal_ts: int


@dataclass
class Position:
    symbol: str
    side: int
    qty: float
    entry: float
    stop: float
    target: float
    opened_ts: int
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
    outcome: str = ""  # "", "target", "drawdown limit" or "daily loss limit"
    outcome_ts: int = 0
    orders: dict[str, Order] = field(default_factory=dict)
    positions: dict[str, Position] = field(default_factory=dict)
    trades: list[Trade] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "State":
        data = dict(data)
        data["orders"] = {k: Order(**v) for k, v in data["orders"].items()}
        data["positions"] = {k: Position(**v) for k, v in data["positions"].items()}
        data["trades"] = [Trade(**t) for t in data["trades"]]
        return cls(**data)


class Engine:
    def __init__(
        self, cfg: Config, state: State | None = None, account_limits: bool = True
    ) -> None:
        self.cfg = cfg
        self.state = state or State(balance=cfg.start_balance)
        self.account_limits = account_limits
        self.tz = ZoneInfo(cfg.day_timezone)
        self.step_seconds = cfg.interval_minutes * 60
        self.cost_rate = (cfg.fee_pct + cfg.slippage_pct) / 100

    def _day(self, ts: int) -> str:
        return datetime.fromtimestamp(ts, self.tz).date().isoformat()

    def _loss_per_unit(self, side: int, entry: float, stop: float) -> float:
        """What one unit loses at the stop, trading costs included."""
        return side * (entry - stop) + self.cost_rate * (entry + stop)

    def open_risk(self) -> float:
        return sum(
            p.qty * self._loss_per_unit(p.side, p.entry, p.stop)
            for p in self.state.positions.values()
        ) + sum(
            o.qty * self._loss_per_unit(o.side, o.ref_price, o.stop)
            for o in self.state.orders.values()
        )

    def floors(self) -> tuple[float, float]:
        """Equity levels for the daily and overall loss limits."""
        return (
            self.state.day_start_balance * (1 - self.cfg.daily_loss_pct / 100),
            self.cfg.start_balance * (1 - self.cfg.max_drawdown_pct / 100),
        )

    def step(
        self, ts: int, bars: dict[str, Bar], signals: dict[str, Signal | None]
    ) -> list[Order]:
        """Process one closed bar per symbol; return newly planned orders."""
        state = self.state
        day = self._day(ts)
        if day != state.day:
            # Only reached with positions open if day-end bars were missing.
            for symbol in [s for s in state.positions if s in bars]:
                self._close(symbol, bars[symbol].open, ts, "day end")
            state.day = day
            state.day_start_balance = state.balance
            state.losses_today = 0

        end = ts + self.step_seconds
        last_bar = self._day(end) != day
        for symbol, bar in bars.items():
            self._fill(symbol, bar)
            self._exits(symbol, bar)
            if last_bar and symbol in state.positions:
                self._close(symbol, bar.close, end, "day end")

        self._check_outcome(end)
        return [
            order
            for symbol, signal in signals.items()
            if signal and (order := self._plan(symbol, signal, bars[symbol]))
        ]

    def _fill(self, symbol: str, bar: Bar) -> None:
        order = self.state.orders.pop(symbol, None)
        if order is None:
            return
        # A late bar or an open already past the stop or target voids the trade.
        if bar.ts - order.signal_ts > 2 * self.step_seconds:
            return
        if (
            order.side * (bar.open - order.stop) <= 0
            or order.side * (order.target - bar.open) <= 0
        ):
            return
        per_unit = self._loss_per_unit(order.side, bar.open, order.stop)
        self.state.positions[symbol] = Position(
            symbol,
            order.side,
            min(order.qty, self.cfg.risk_per_trade / per_unit),
            bar.open,
            order.stop,
            order.target,
            bar.ts,
            bar.open,
        )

    def _exits(self, symbol: str, bar: Bar) -> None:
        pos = self.state.positions.get(symbol)
        if pos is None:
            return
        adverse, favourable = (
            (bar.low, bar.high) if pos.side == 1 else (bar.high, bar.low)
        )
        pos.worst = adverse
        end = bar.ts + self.step_seconds
        # If a bar touches both levels, assume the stop came first.
        if pos.side * (adverse - pos.stop) <= 0:
            # A gap through the stop fills at the open, which is worse.
            price = (
                min(pos.stop, bar.open) if pos.side == 1 else max(pos.stop, bar.open)
            )
            self._close(symbol, price, end, "stop")
        elif pos.side * (favourable - pos.target) >= 0:
            self._close(symbol, pos.target, end, "target")

    def _close(self, symbol: str, price: float, ts: int, reason: str) -> None:
        pos = self.state.positions.pop(symbol)
        costs = pos.qty * (pos.entry + price) * self.cost_rate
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
        state = self.state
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
        elif state.balance >= self.cfg.start_balance * (1 + self.cfg.target_pct / 100):
            state.outcome = "target"
        if state.outcome:
            state.outcome_ts = ts

    def _plan(self, symbol: str, signal: Signal, bar: Bar) -> Order | None:
        """Turn a signal into an order, or None if any rule forbids it."""
        cfg, state = self.cfg, self.state
        end = bar.ts + self.step_seconds
        if state.outcome or symbol in state.positions or symbol in state.orders:
            return None
        if state.losses_today >= cfg.max_losses_per_day:
            return None
        if self._day(end + int(cfg.no_entry_last_hours * 3600)) != state.day:
            return None

        entry = bar.close
        distance = signal.side * (entry - signal.stop)
        if distance < entry * cfg.min_stop_pct / 100:
            return None
        per_unit = self._loss_per_unit(signal.side, entry, signal.stop)
        used = sum(p.qty * p.entry for p in state.positions.values()) + sum(
            o.qty * o.ref_price for o in state.orders.values()
        )
        room = max(0.0, state.balance * cfg.leverage - used)
        qty = min(cfg.risk_per_trade / per_unit, room / entry)
        if qty <= 0:
            return None

        # Losses already taken today count against the same cap as open risk.
        lost_today = max(0.0, state.day_start_balance - state.balance)
        exposure = self.open_risk() + qty * per_unit
        if exposure + lost_today > cfg.max_open_risk + 0.01:
            return None
        if self.account_limits and state.balance - exposure <= max(self.floors()):
            return None

        target = entry + signal.side * cfg.reward_ratio * distance
        if target <= 0:
            return None
        order = Order(symbol, signal.side, qty, entry, signal.stop, target, bar.ts)
        state.orders[symbol] = order
        return order
