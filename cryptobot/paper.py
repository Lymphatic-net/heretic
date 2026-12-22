"""Paper trading on live prices, with an order ticket for every entry."""

import csv
import json
import os
import time
import urllib.request
from dataclasses import asdict, fields
from datetime import datetime, timezone
from pathlib import Path

from .config import Config
from .engine import Engine, Position, State, Trade
from .feeds import HOUR, Bar, kraken_bars
from .news import Calendar
from .strategy import signals


def ticket(pos: Position, cfg: Config, price_now: float, news_known: bool) -> str:
    distance = abs(pos.entry - pos.stop)
    lines = [
        f"{'BUY / LONG' if pos.side == 1 else 'SELL / SHORT'} {pos.symbol}",
        f"  quantity     {pos.qty:.6g}",
        f"  entry        {pos.entry:.6g} (price now {price_now:.6g})",
        f"  stop loss    {pos.stop:.6g} ({distance / pos.entry:.2%} away)",
        f"  take profit  {pos.target:.6g}",
        f"  loss at stop ${pos.qty * distance:.2f} plus costs",
        f"  close by the end of the day ({cfg.day_timezone})",
    ]
    if not news_known:
        lines.append("  NEWS CALENDAR UNAVAILABLE: check for releases yourself")
    return "\n".join(lines)


def notify(text: str, cfg: Config) -> None:
    print(text, flush=True)
    if not cfg.notify_url:
        return
    try:
        request = urllib.request.Request(cfg.notify_url, data=text.encode())
        urllib.request.urlopen(request, timeout=10).close()
    except (OSError, ValueError) as error:
        print(f"Notification failed: {error}", flush=True)


class PaperTrader:
    def __init__(self, cfg: Config, data_dir: Path) -> None:
        self.cfg = cfg
        self.data_dir = data_dir
        self.path = data_dir / "paper_state.json"
        self.settings = {k: v for k, v in asdict(cfg).items() if k != "notify_url"}
        self.last_ts = 0
        state = None
        if self.path.exists():
            saved = json.loads(self.path.read_text())
            if saved.get("settings") != self.settings:
                raise SystemExit(
                    f"{self.path} was made with different settings or an older "
                    "version. Move it away to start a new paper account."
                )
            self.last_ts = saved["last_ts"]
            state = State.from_dict(saved["account"])
        self.calendar = Calendar(cfg, data_dir / "news.json")
        self.engine = Engine(cfg, state, blocked=self.calendar.blocks)

    def save(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "settings": self.settings,
            "last_ts": self.last_ts,
            "account": self.engine.state.to_dict(),
        }
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, indent=1))
        os.replace(temporary, self.path)
        with open(self.data_dir / "paper_trades.csv", "w", newline="") as file:
            writer = csv.DictWriter(file, [f.name for f in fields(Trade)])
            writer.writeheader()
            writer.writerows(asdict(t) for t in self.engine.state.trades)

    def _announce(
        self, symbol: str, attempt: Position | str | None, price: float, live: bool
    ) -> None:
        if isinstance(attempt, Position):
            text = ticket(attempt, self.cfg, price, self.calendar.available)
            if not live:
                text = f"MISSED (seen after the hour closed), skip: {text}"
            notify(text, self.cfg)
        elif attempt:
            print(f"{symbol} reached its level, no trade: {attempt}", flush=True)

    def poll(self, now: float) -> None:
        """Process newly closed hours, then check the hour in progress."""
        self.calendar.refresh()
        history: dict[str, list[Bar]] = {}
        forming: dict[str, Bar] = {}
        for symbol in self.cfg.symbols:
            bars = kraken_bars(symbol)
            history[symbol] = [b for b in bars if b.ts + HOUR <= now]
            if bars[-1].ts <= now < bars[-1].ts + HOUR:
                forming[symbol] = bars[-1]
        self._closed_hours(history)
        for symbol, bar in forming.items():
            attempt = self.engine.try_enter(symbol, bar)
            self._announce(symbol, attempt, bar.close, live=True)
        self.save()

    def _closed_hours(self, history: dict[str, list[Bar]]) -> None:
        state = self.engine.state
        times = sorted({b.ts for bars in history.values() for b in bars})
        if not self.last_ts:
            # First run: earlier hours are warm-up only, never traded.
            self.last_ts = times[-2]
        if times[-1] <= self.last_ts:
            return
        if times[0] > self.last_ts + HOUR:
            print("Warning: offline too long, some hours were never seen.", flush=True)
        rows: dict[int, tuple[dict, dict]] = {}
        for symbol, bars in history.items():
            for bar, signal in zip(bars, signals(bars, self.cfg), strict=True):
                if bar.ts > self.last_ts:
                    row = rows.setdefault(bar.ts, ({}, {}))
                    row[0][symbol] = bar
                    row[1][symbol] = signal
        for ts in sorted(rows):
            closed, outcome = len(state.trades), state.outcome
            bars_now = rows[ts][0]
            for symbol, attempt in self.engine.step(ts, *rows[ts]).items():
                self._announce(symbol, attempt, bars_now[symbol].close, live=False)
            for t in state.trades[closed:]:
                notify(
                    f"CLOSED {t.symbol} {t.side} at {t.exit:.6g} ({t.reason}): "
                    f"${t.pnl:+.2f}, balance ${state.balance:.2f}",
                    self.cfg,
                )
            if state.outcome and not outcome:
                notify(f"Account finished: {state.outcome}. No more trades.", self.cfg)
            self.last_ts = ts
            self.save()

    def status(self) -> str:
        state = self.engine.state
        lines = [
            (
                f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC | "
                f"balance ${state.balance:.2f} | {len(state.positions)} open, "
                f"{len(state.trades)} closed | at risk ${self.engine.open_risk():.2f}"
            )
        ]
        lines += [
            f"  watching {symbol}: {'long above' if s.side == 1 else 'short below'} "
            f"{s.level:.6g}, stop {s.stop:.6g}"
            for symbol, s in state.signals.items()
            if symbol not in state.positions
        ]
        return "\n".join(lines)

    def run(self, once: bool) -> None:
        shown = -1
        while True:
            try:
                self.poll(time.time())
                if self.last_ts != shown:
                    print(self.status(), flush=True)
                    shown = self.last_ts
            except (OSError, RuntimeError, ValueError) as error:
                # Unprocessed hours are picked up by the next poll.
                print(f"Poll failed: {error}", flush=True)
                if once:
                    raise SystemExit(1) from error
            if once:
                return
            time.sleep(60)
