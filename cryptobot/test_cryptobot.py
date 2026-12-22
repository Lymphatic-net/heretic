"""Run with: python3 -m unittest cryptobot.test_cryptobot"""

import json
import random
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from .backtest import build_timeline, replay
from .config import Config
from .engine import Engine, Position, State
from .feeds import HOUR, Bar
from .news import Calendar, Event, parse
from .paper import PaperTrader
from .strategy import Signal, signals

DAY0 = 1_750_032_000 // 86400 * 86400  # midnight UTC
FREE: dict[str, Any] = {"fee_pct": 0.0, "slippage_pct": 0.0}
LONG = Signal(1, 100, 98)


def bar(hour, open_, high, low, close):
    return Bar(DAY0 + hour * HOUR, open_, high, low, close)


def flat(hour, price=99.0):
    return bar(hour, price, price, price, price)


def step(engine, b, signal=None, symbol="X-USD"):
    return engine.step(b.ts, {symbol: b}, {symbol: signal}).get(symbol)


def walk(count, seed, first=DAY0):
    rng = random.Random(seed)
    price, bars = 100.0, []
    for i in range(count):
        close = price * (1 + rng.gauss(0, 0.008))
        high = max(price, close) * (1 + abs(rng.gauss(0, 0.004)))
        low = min(price, close) * (1 - abs(rng.gauss(0, 0.004)))
        bars.append(Bar(first + i * HOUR, price, high, low, close))
        price = close
    return bars


class EngineTests(unittest.TestCase):
    def armed(self, signal=LONG, start=0, symbol="X-USD", **overrides):
        engine = Engine(Config(**{**FREE, **overrides}))
        step(engine, flat(start), signal, symbol)
        return engine

    def test_long_enters_at_level_with_rule_size_and_target(self):
        pos = step(self.armed(), bar(1, 99, 101, 98.5, 100.5))
        self.assertEqual((pos.entry, pos.target, pos.qty), (100, 104, 17.5))

    def test_no_entry_until_level_trades(self):
        self.assertIsNone(step(self.armed(), bar(1, 99, 100, 98.5, 99)))

    def test_open_beyond_level_enters_at_open(self):
        pos = step(self.armed(), bar(1, 101, 102, 100.5, 101))
        self.assertEqual(pos.entry, 101)
        self.assertAlmostEqual(pos.qty, 35 / 3)

    def test_short_hits_target(self):
        engine = self.armed(Signal(-1, 98, 100))
        pos = step(engine, bar(1, 99, 99, 97, 97.5))
        self.assertEqual((pos.entry, pos.target), (98, 94))
        step(engine, bar(2, 97.5, 98, 93, 94))
        self.assertAlmostEqual(engine.state.trades[0].pnl, 70)

    def test_stop_assumed_first(self):
        engine = self.armed()
        step(engine, bar(1, 99, 110, 97, 105))
        self.assertAlmostEqual(engine.state.trades[0].pnl, -35)

    def test_gap_through_stop_fills_at_open(self):
        engine = self.armed()
        step(engine, bar(1, 99, 101, 99, 100))
        step(engine, bar(2, 95, 96, 94, 95))
        self.assertEqual(engine.state.trades[0].exit, 95)

    def test_costs_come_on_top_of_risk(self):
        engine = self.armed(fee_pct=0.02, slippage_pct=0.05)
        step(engine, bar(1, 99, 101, 97, 99))
        self.assertAlmostEqual(engine.state.trades[0].pnl, -35 - 17.5 * 198 * 0.0007)

    def test_tight_stops_skipped(self):
        coin = self.armed(Signal(1, 100, 99.31))
        self.assertEqual(step(coin, bar(1, 99.5, 101, 99.4, 100)), "stop too tight")
        for stop, ok in ((99.5, True), (99.6, False)):
            gold = self.armed(Signal(1, 100, stop), start=13, symbol="PAXG-USD")
            result = step(gold, bar(14, 99.7, 100.1, 99.7, 100), symbol="PAXG-USD")
            self.assertEqual(isinstance(result, Position), ok)

    def test_gold_hours_are_6_to_14_phoenix(self):
        # Phoenix is UTC-7 all year, so the window is 13:00 to 21:00 UTC.
        for hour, ok in ((12, False), (13, True), (20, True), (21, False)):
            engine = self.armed(start=hour - 1, symbol="PAXG-USD")
            result = step(engine, bar(hour, 99, 101, 99, 100), symbol="PAXG-USD")
            self.assertEqual(isinstance(result, Position), ok, hour)

    def test_closed_at_day_end(self):
        engine = self.armed()
        for hour in range(1, 24):
            step(engine, bar(hour, 100, 101, 99, 100.5))
        self.assertEqual(engine.state.trades[0].reason, "day end")
        self.assertEqual(engine.state.positions, {})

    def test_two_losses_stop_the_day_only(self):
        engine = self.armed(max_entries_per_symbol=0)
        lose = (99, 101, 97, 99)
        step(engine, bar(1, *lose), LONG)
        step(engine, bar(2, *lose), LONG)
        self.assertEqual(step(engine, bar(3, *lose)), "daily stop")
        step(engine, flat(23), LONG)
        self.assertIsInstance(step(engine, bar(24, *lose)), Position)

    def test_one_entry_per_symbol_per_day(self):
        engine = self.armed()
        step(engine, bar(1, 99, 101, 97, 99), LONG)
        self.assertEqual(step(engine, bar(2, 99, 101, 99, 99)), "already traded today")

    def test_three_trades_open_at_most(self):
        engine = Engine(Config(**FREE))
        names = [f"{x}-USD" for x in "ABCD"]
        engine.step(DAY0, dict.fromkeys(names, flat(0)), dict.fromkeys(names, LONG))
        b = bar(1, 99, 101, 99, 100)
        results = engine.step(b.ts, dict.fromkeys(names, b), {})
        self.assertEqual(results["D-USD"], "open risk cap")
        self.assertAlmostEqual(engine.open_risk(), 105)

    def test_loss_limit_blocks_entry(self):
        engine = Engine(Config(**FREE), State(balance=4734))
        step(engine, flat(0), LONG)
        self.assertNotIsInstance(step(engine, bar(1, 99, 101, 99, 100)), Position)

    def test_random_market_never_breaks_rules(self):
        cfg = Config(symbols=[f"{x}-USD" for x in "ABCDE"], **FREE)
        history = {s: walk(4000, i) for i, s in enumerate(cfg.symbols)}
        trades = replay(build_timeline(history, cfg), cfg, False)[0].trades
        self.assertGreater(len(trades), 50)
        seen = set()
        for t in trades:
            self.assertGreaterEqual(t.pnl, -35.01)
            self.assertEqual((t.closed_ts - 1) // 86400, t.opened_ts // 86400)
            key = (t.symbol, t.opened_ts // 86400)
            self.assertNotIn(key, seen)
            seen.add(key)


class StrategyTests(unittest.TestCase):
    def test_levels_match_rule_written_out_plainly(self):
        cfg, bars = Config(), walk(24 * 40, 3)
        result = signals(bars, cfg)
        found = 0
        for i in range(len(bars)):
            days = [bars[d : d + 24] for d in range(0, (i + 1) // 24 * 24, 24)]
            if len(days) < 20:
                self.assertIsNone(result[i])
                continue
            closes = [d[-1].close for d in days[-20:]]
            recent = bars[i - 19 : i + 1]
            if closes[-1] > sum(closes) / 20:
                want = Signal(
                    1, max(b.high for b in days[-1]), min(b.low for b in recent)
                )
            else:
                want = Signal(
                    -1, min(b.low for b in days[-1]), max(b.high for b in recent)
                )
            self.assertEqual(result[i], want)
            found += 1
        self.assertGreater(found, 400)

    def test_future_bars_do_not_change_signals(self):
        cfg, bars = Config(), walk(700, 5)
        full = signals(bars, cfg)
        for cut in range(480, 700, 13):
            self.assertEqual(signals(bars[:cut], cfg), full[:cut])


class NewsTests(unittest.TestCase):
    def test_classification(self):
        def row(country, title, impact="High"):
            date = "2026-12-23T08:30:00-05:00"
            return {"country": country, "title": title, "impact": impact, "date": date}

        events = parse(
            [
                row("USD", "CPI m/m"),
                row("USD", "FOMC Statement"),
                row("EUR", "ECB Press Conference"),
                row("EUR", "German CPI"),
                row("USD", "Pending Home Sales", "Medium"),
            ]
        )
        self.assertEqual([e.gold_only for e in events], [False, True, True])

    def test_window(self):
        with tempfile.TemporaryDirectory() as folder:
            calendar = Calendar(Config(), Path(folder) / "news.json")
        at = DAY0 + 13 * HOUR + 1800  # 13:30
        calendar.events = [Event(at, "CPI", False)]
        hours = [h for h in range(24) if calendar.blocks("X-USD", DAY0 + h * HOUR)]
        self.assertEqual(hours, [13])
        calendar.events = [Event(DAY0 + 14 * HOUR, "Fed", True)]
        hours = [h for h in range(24) if calendar.blocks("PAXG-USD", DAY0 + h * HOUR)]
        self.assertEqual(hours, [13])
        self.assertFalse(calendar.blocks("X-USD", DAY0 + 13 * HOUR))


class PaperTests(unittest.TestCase):
    def test_live_polling_and_restarts_match_backtest(self):
        """Polling mid-hour with restarts must trade exactly like one replay."""
        cfg = Config(symbols=["A-USD"])
        bars = walk(24 * 60, 4)
        first = 24 * 30

        with (
            tempfile.TemporaryDirectory() as folder,
            patch(f"{__package__}.paper.kraken_bars") as feed,
            patch.object(Calendar, "refresh"),
            patch("builtins.print"),
        ):
            for i in range(first, len(bars)):
                trader = PaperTrader(cfg, Path(folder))
                b = bars[i]
                # Mid-hour the forming bar shows only its open so far.
                partial = Bar(b.ts, b.open, b.open, b.open, b.open)
                for forming, minute in ((partial, 1), (b, 59)):
                    feed.return_value = [*bars[max(0, i - 719) : i], forming]
                    trader.poll(b.ts + minute * 60)
            saved = json.loads((Path(folder) / "paper_state.json").read_text())

        engine = Engine(cfg)
        levels = signals(bars, cfg)
        for i in range(first - 1, len(bars) - 1):
            engine.step(bars[i].ts, {"A-USD": bars[i]}, {"A-USD": levels[i]})
        expected = engine.state.to_dict()["trades"]
        self.assertGreater(len(expected), 5)
        self.assertEqual(saved["account"]["trades"], expected)

    def test_changed_settings_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            PaperTrader(Config(), Path(folder)).save()
            with self.assertRaises(SystemExit):
                PaperTrader(Config(risk_per_trade=50), Path(folder))


if __name__ == "__main__":
    unittest.main()
