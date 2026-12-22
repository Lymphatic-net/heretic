"""Command line: python3 -m cryptobot {backtest,paper}"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .backtest import report
from .config import Config, load
from .feeds import Bar, binance_month, last_full_months
from .paper import PaperTrader

DATA_DIR = Path(__file__).parent / "data"


def load_history(cfg: Config, months: int) -> dict[str, list[Bar]]:
    jobs = [(s, m) for s in cfg.symbols for m in last_full_months(months)]
    history: dict[str, list[Bar]] = {s: [] for s in cfg.symbols}
    with ThreadPoolExecutor(8) as pool:
        parts = pool.map(lambda job: binance_month(*job, DATA_DIR), jobs)
        for (symbol, _), bars in zip(jobs, parts, strict=True):
            history[symbol] += bars
    return history


def main() -> None:
    parser = argparse.ArgumentParser(prog="cryptobot", description=__doc__)
    parser.add_argument("--config", help="JSON settings file")
    commands = parser.add_subparsers(dest="command", required=True)
    backtest = commands.add_parser("backtest", help="test the rules on past prices")
    backtest.add_argument("--months", type=int, default=36)
    paper = commands.add_parser("paper", help="trade live prices with pretend money")
    paper.add_argument("--once", action="store_true", help="check once, then exit")
    args = parser.parse_args()

    cfg = load(args.config)
    if args.command == "backtest":
        print(report(load_history(cfg, args.months), cfg))
    else:
        try:
            PaperTrader(cfg, DATA_DIR).run(args.once)
        except KeyboardInterrupt:
            print("\nStopped. State is saved; run again to resume.")


if __name__ == "__main__":
    main()
