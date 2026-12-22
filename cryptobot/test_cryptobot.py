"""Run with: python3 -m unittest cryptobot.test_cryptobot"""

import json
import random
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from .backtest import build_timeline, replay
from .config import Config
from .engine import Engine, State
from .feeds import Bar
from .paper import PaperTrader
from .strategy import Signal, signal_at

HOUR = 3600
DAY0 = 1_750_032_000 // 86400 * 86400
FREE: dict[str, Any] = {"fee_pct": 0.0, "slippage_pct": 0.0}


def bar(hour, open_, high, low, close):
    return Bar(DAY0 + hour * HOUR, open_, high, low, close)


def step(engine, b, signal=None, symbol="X-USD"):
    return engine.step(b.ts, {symbol: b}, {symbol: signal})


def walk(count, seed, end=None):
    rng = random.Random(seed)
    first = DAY0 if end is None else end - count * HOUR
    price, bars = 100.0, []
    for i in range(count):
        close = price * (1 + rng.gauss(0, 0.01))
        high = max(price, close) * (1 + abs(rng.gauss(0, 0.004)))
        low = min(price, close) * (1 - abs(rng.gauss(0, 0.004)))
        bars.append(Bar(first + i * HOUR, price, high, low, close))
        price = close
    return bars


class EngineTests(unittest.TestCase):
    def open_long(self, **overrides):
        engine = Engine(Config(**{**FREE, **overrides}))
        (order,) = step(engine, bar(0, 100, 100, 100, 100), Signal(1, 98))
        return engine, order

    def test_size_and_target(self):
        _, order = self.open_long()
        self.assertAlmostEqual(order.qty, 17.5)
        self.assertAlmostEqual(order.target, 104)

    def test_short_target(self):
        engine = Engine(Config(**FREE))
        (order,) = step(engine, bar(0, 100, 100, 100, 100), Signal(-1, 102))
        self.assertAlmostEqual(order.target, 96)
        step(engine, bar(1, 100, 100, 95, 97))
        self.assertAlmostEqual(engine.state.trades[0].pnl, 70)

    def test_stop_loses_exactly_risk_with_costs(self):
        engine, _ = self.open_long(fee_pct=0.02, slippage_pct=0.05)
        step(engine, bar(1, 100, 100, 97, 99))
        self.assertAlmostEqual(engine.state.trades[0].pnl, -35)

    def test_stop_assumed_first_when_both_hit(self):
        engine, _ = self.open_long()
        step(engine, bar(1, 100, 110, 90, 100))
        self.assertEqual(engine.state.trades[0].reason, "stop")

    def test_gap_through_stop_fills_at_open(self):
        engine, _ = self.open_long()
        step(engine, bar(1, 100, 101, 99, 100))
        step(engine, bar(2, 95, 96, 94, 95))
        self.assertAlmostEqual(engine.state.trades[0].exit, 95)

    def test_worse_fill_shrinks_size(self):
        engine, _ = self.open_long()
        step(engine, bar(1, 101, 102, 100, 101))
        self.assertAlmostEqual(engine.state.positions["X-USD"].qty, 35 / 3)

    def test_leverage_cap(self):
        _, order = self.open_long(leverage=0.1)
        self.assertAlmostEqual(order.qty, 5)

    def test_closed_at_day_end(self):
        engine, _ = self.open_long()
        for hour in range(1, 24):
            step(engine, bar(hour, 100, 101, 99, 100.5))
        self.assertEqual(engine.state.trades[0].reason, "day end")
        self.assertEqual(engine.state.positions, {})

    def test_two_losses_stop_the_day_only(self):
        engine, _ = self.open_long()
        step(engine, bar(1, 100, 100, 97, 100), Signal(1, 98))
        step(engine, bar(2, 100, 100, 97, 100))
        self.assertEqual(engine.state.losses_today, 2)
        self.assertEqual(step(engine, bar(3, 100, 100, 100, 100), Signal(1, 98)), [])
        self.assertEqual(
            len(step(engine, bar(24, 100, 100, 100, 100), Signal(1, 98))), 1
        )

    def test_open_risk_cap(self):
        engine = Engine(Config(**FREE))
        names = ["A-USD", "B-USD", "C-USD"]
        b = bar(0, 100, 100, 100, 100)
        orders = engine.step(
            b.ts, dict.fromkeys(names, b), dict.fromkeys(names, Signal(1, 98))
        )
        self.assertEqual(len(orders), 2)

    def test_no_late_entries(self):
        engine = Engine(Config(**FREE))
        self.assertEqual(step(engine, bar(20, 100, 100, 100, 100), Signal(1, 98)), [])

    def test_drawdown_floor_blocks_entries(self):
        engine = Engine(Config(**FREE), State(balance=4730))
        self.assertEqual(step(engine, bar(0, 100, 100, 100, 100), Signal(1, 98)), [])

    def test_target_stops_trading(self):
        engine, _ = self.open_long(target_pct=1.0)
        self.assertEqual(step(engine, bar(1, 100, 105, 100, 104), Signal(1, 100)), [])
        self.assertEqual(engine.state.outcome, "target")

    def test_random_market_never_breaks_rules(self):
        cfg = Config(symbols=["A-USD", "B-USD"])
        history = {"A-USD": walk(4000, 1), "B-USD": walk(4000, 2)}
        trades = replay(build_timeline(history, cfg), cfg, False).trades
        self.assertGreater(len(trades), 50)
        daily = {}
        for t in trades:
            self.assertGreaterEqual(t.pnl, -35.01)
            day = (t.closed_ts - 1) // 86400
            self.assertEqual(day, t.opened_ts // 86400)
            daily[day] = daily.get(day, 0) + t.pnl
        self.assertGreaterEqual(min(daily.values()), -70.02)


class StrategyTests(unittest.TestCase):
    def test_future_bars_do_not_change_signals(self):
        cfg = Config()
        bars = walk(600, 3)
        for i in range(0, 600, 7):
            self.assertEqual(signal_at(bars, i, cfg), signal_at(bars[: i + 1], i, cfg))


class PaperTests(unittest.TestCase):
    def test_restart_matches_uninterrupted_run(self):
        now = int(time.time()) // HOUR * HOUR
        cfg = Config(symbols=["A-USD"])
        bars = walk(700, 4, end=now)

        def run(cuts):
            with tempfile.TemporaryDirectory() as folder:
                for cut in cuts:
                    trader = PaperTrader(cfg, Path(folder))
                    with (
                        patch(f"{__package__}.paper.kraken_recent") as feed,
                        patch("builtins.print"),
                    ):
                        feed.return_value = bars[:cut]
                        trader.poll()
                return json.loads((Path(folder) / "paper_state.json").read_text())

        whole = run([150, 700])
        self.assertGreater(len(whole["account"]["trades"]), 3)
        self.assertEqual(whole, run([150, *range(151, 701, 3), 700]))


if __name__ == "__main__":
    unittest.main()
