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
from .engine import Engine, Order, State, Trade
from .feeds import kraken_recent
from .strategy import signal_at


def ticket(order: Order, cfg: Config, risk: float) -> str:
    def price(value: float) -> str:
        return f"{value:.6g}"

    distance = abs(order.ref_price - order.stop)
    return (
        f"{'BUY / LONG' if order.side == 1 else 'SELL / SHORT'} {order.symbol}\n"
        f"  quantity     {order.qty:.6g}\n"
        f"  entry near   {price(order.ref_price)}\n"
        f"  stop loss    {price(order.stop)} ({distance / order.ref_price:.2%} away)\n"
        f"  take profit  {price(order.target)}\n"
        f"  loss at stop ${risk:.2f} incl. costs\n"
        f"  close by the end of the day ({cfg.day_timezone})"
    )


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
        self.last_ts = 0
        state = None
        if self.path.exists():
            saved = json.loads(self.path.read_text())
            self.last_ts = saved["last_ts"]
            state = State.from_dict(saved["account"])
        self.engine = Engine(cfg, state)

    def save(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {"last_ts": self.last_ts, "account": self.engine.state.to_dict()}
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, indent=1))
        os.replace(temporary, self.path)
        with open(self.data_dir / "paper_trades.csv", "w", newline="") as file:
            writer = csv.DictWriter(file, [f.name for f in fields(Trade)])
            writer.writeheader()
            writer.writerows(asdict(t) for t in self.engine.state.trades)

    def poll(self) -> None:
        """Process every bar that closed since the last poll."""
        cfg, state = self.cfg, self.engine.state
        step = cfg.interval_minutes * 60
        history = {s: kraken_recent(s, cfg.interval_minutes) for s in cfg.symbols}
        index = {
            s: {bar.ts: i for i, bar in enumerate(bars)} for s, bars in history.items()
        }
        times = sorted({ts for lookup in index.values() for ts in lookup})
        if not self.last_ts:
            # First run: earlier bars are warm-up only, never traded.
            self.last_ts = times[-2]
        elif times[0] > self.last_ts + step:
            print("Warning: offline too long, some bars were never seen.", flush=True)

        for ts in (t for t in times if t > self.last_ts):
            present = {s: lookup[ts] for s, lookup in index.items() if ts in lookup}
            bars = {s: history[s][i] for s, i in present.items()}
            signals = {s: signal_at(history[s], i, cfg) for s, i in present.items()}
            closed = len(state.trades)
            had_outcome = state.outcome
            fresh = time.time() - (ts + step) < step / 2
            orders = self.engine.step(ts, bars, signals)
            for t in state.trades[closed:]:
                notify(
                    f"CLOSED {t.symbol} {t.side} at {t.exit:.6g} ({t.reason}): "
                    f"${t.pnl:+.2f}, balance ${state.balance:.2f}",
                    cfg,
                )
            for order in orders:
                risk = order.qty * self.engine._loss_per_unit(
                    order.side, order.ref_price, order.stop
                )
                text = ticket(order, cfg, risk)
                notify(text if fresh else f"MISSED while offline, skip: {text}", cfg)
            if state.outcome and not had_outcome:
                notify(f"Account {state.outcome} reached. No further trades.", cfg)
            self.last_ts = ts
            self.save()
        self.save()

    def status(self) -> str:
        state = self.engine.state
        return (
            f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC | balance ${state.balance:.2f} | "
            f"{len(state.positions)} open, {len(state.orders)} pending, "
            f"{len(state.trades)} closed | at risk ${self.engine.open_risk():.2f}"
        )

    def run(self, once: bool) -> None:
        step = self.cfg.interval_minutes * 60
        while True:
            try:
                self.poll()
                print(self.status(), flush=True)
            except (OSError, RuntimeError, ValueError) as error:
                # Unprocessed bars are picked up by the next poll.
                print(f"Poll failed: {error}", flush=True)
                if once:
                    raise SystemExit(1) from error
                time.sleep(60)
                continue
            if once:
                return
            time.sleep(step - time.time() % step + 10)
