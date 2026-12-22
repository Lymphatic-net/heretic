"""Public market data. No account or API key is involved."""

import json
import time
import urllib.error
import urllib.request
from dataclasses import astuple, dataclass
from pathlib import Path


@dataclass(frozen=True)
class Bar:
    ts: int  # open time, unix seconds
    open: float
    high: float
    low: float
    close: float


def _get(url: str):
    request = urllib.request.Request(url, headers={"User-Agent": "cryptobot"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code != 429 and error.code < 500:
                raise
            if attempt == 4:
                raise
        except (OSError, ValueError):
            if attempt == 4:
                raise
        time.sleep(2**attempt)


def kraken_recent(symbol: str, interval_minutes: int) -> list[Bar]:
    """The latest ~720 closed bars."""
    base, quote = symbol.split("-")
    pair = {"BTC": "XBT"}.get(base, base) + quote
    data = _get(
        f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval={interval_minutes}"
    )
    if data["error"]:
        raise RuntimeError(f"Kraken rejected {symbol}: {data['error']}")
    rows = next(value for key, value in data["result"].items() if key != "last")
    now = time.time()
    return [
        Bar(int(r[0]), *(float(x) for x in r[1:5]))
        for r in rows
        if r[0] + interval_minutes * 60 <= now  # the last row is still forming
    ]


def coinbase_history(
    symbol: str, interval_minutes: int, days: int, cache_dir: Path
) -> list[Bar]:
    """Long history for backtests, cached per symbol, range and end date."""
    step = interval_minutes * 60
    end = int(time.time()) // 86400 * 86400
    start = end - days * 86400
    cache = cache_dir / f"{symbol}-{interval_minutes}m-{days}d-{end}.json"
    if cache.exists():
        return [Bar(*row) for row in json.loads(cache.read_text())]

    bars: dict[int, Bar] = {}
    cursor = start
    while cursor < end:
        stop = min(cursor + 299 * step, end)
        rows = _get(
            f"https://api.exchange.coinbase.com/products/{symbol}/candles"
            f"?granularity={step}&start={cursor}&end={stop}"
        )
        for ts, low, high, open_, close, _volume in rows:
            if start <= ts < end:
                bars[ts] = Bar(ts, float(open_), float(high), float(low), float(close))
        cursor = stop + step
        time.sleep(0.12)
    result = [bars[ts] for ts in sorted(bars)]
    if not result:
        raise RuntimeError(f"No history for {symbol}")
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps([astuple(bar) for bar in result]))
    return result
