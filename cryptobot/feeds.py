"""Public hourly market data. No account or API key is involved."""

import csv
import io
import json
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import astuple, dataclass
from datetime import datetime, timezone
from pathlib import Path

HOUR = 3600


@dataclass(frozen=True)
class Bar:
    ts: int  # open time, unix seconds
    open: float
    high: float
    low: float
    close: float


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "cryptobot"})
    attempt = 0
    while True:
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if attempt == 3 or (error.code != 429 and error.code < 500):
                raise
        except OSError:
            if attempt == 3:
                raise
        time.sleep(2**attempt)
        attempt += 1


def kraken_bars(symbol: str) -> list[Bar]:
    """The latest ~720 hourly bars. The last one is still forming."""
    base, quote = symbol.split("-")
    pair = {"BTC": "XBT", "DOGE": "XDG"}.get(base, base) + quote
    data = json.loads(
        fetch(f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=60")
    )
    if data["error"]:
        raise RuntimeError(f"Kraken rejected {symbol}: {data['error']}")
    rows = next(value for key, value in data["result"].items() if key != "last")
    return [Bar(int(r[0]), *(float(x) for x in r[1:5])) for r in rows]


def last_full_months(count: int) -> list[str]:
    today = datetime.now(timezone.utc)
    index = today.year * 12 + today.month - 1
    return [f"{i // 12}-{i % 12 + 1:02d}" for i in range(index - count, index)]


def binance_month(symbol: str, month: str, cache_dir: Path) -> list[Bar]:
    """One month from Binance's public archive, cached on disk."""
    cache = cache_dir / f"{symbol}-{month}.json"
    if cache.exists():
        return [Bar(*row) for row in json.loads(cache.read_text())]
    pair = symbol.split("-")[0] + "USDT"
    raw = fetch(
        "https://data.binance.vision/data/spot/monthly/klines/"
        f"{pair}/1h/{pair}-1h-{month}.zip"
    )
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        text = archive.read(archive.namelist()[0]).decode()
    bars = []
    for row in csv.reader(io.StringIO(text)):
        if not row[0].isdigit():
            continue
        stamp = int(row[0])
        # The archive switched from milliseconds to microseconds in 2025.
        ts = stamp // (1_000_000 if stamp > 10**14 else 1000)
        bars.append(Bar(ts, *(float(x) for x in row[1:5])))
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps([astuple(bar) for bar in bars]))
    return bars
