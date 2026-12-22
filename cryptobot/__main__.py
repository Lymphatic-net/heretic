"""Command line: python3 -m cryptobot {backtest,paper}"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .backtest import report
from .config import load
from .feeds import coinbase_history
from .paper import PaperTrader

DATA_DIR = Path(__file__).parent / "data"


def main() -> None:
    parser = argparse.ArgumentParser(prog="cryptobot", description=__doc__)
    parser.add_argument("--config", help="JSON settings file")
    commands = parser.add_subparsers(dest="command", required=True)
    backtest = commands.add_parser("backtest", help="test the rules on past prices")
    backtest.add_argument("--days", type=int, default=365)
    paper = commands.add_parser("paper", help="trade live prices with pretend money")
    paper.add_argument("--once", action="store_true", help="check once, then exit")
    args = parser.parse_args()

    cfg = load(args.config)
    if args.command == "backtest":
        # Two at a time stays well inside Coinbase's public rate limit.
        with ThreadPoolExecutor(2) as pool:
            histories = pool.map(
                lambda s: coinbase_history(
                    s, cfg.interval_minutes, args.days, DATA_DIR
                ),
                cfg.symbols,
            )
            history = dict(zip(cfg.symbols, histories, strict=True))
        print(report(history, cfg))
    else:
        try:
            PaperTrader(cfg, DATA_DIR).run(args.once)
        except KeyboardInterrupt:
            print("\nStopped. State is saved; run again to resume.")


if __name__ == "__main__":
    main()
