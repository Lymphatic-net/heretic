# cryptobot

A rule-based crypto bot that backtests a breakout strategy, then trades it on
live prices with pretend money. Every entry is also printed as an order ticket
(quantity, stop, take-profit) that can be placed by hand.

It is independent of Heretic, needs only Python 3.10+, and uses public market
data, so there are no API keys. **It cannot place real orders.**

Run from the repository root:

```sh
python3 -m cryptobot backtest               # last 36 full months (Binance)
python3 -m cryptobot paper                  # paper trade live prices (Kraken)
python3 -m unittest cryptobot.test_cryptobot
```

Paper trading checks prices once a minute, so a ticket arrives shortly after a
level breaks. Exits are logged when the hour closes. State and a trade log
(`paper_trades.csv`) are kept in `cryptobot/data/`. Stop it any time and run it
again to resume. After changing settings, move `paper_state.json` away to start
a new paper account.

## Rules

- **Trend:** previous day's close above its 20-day average allows longs only;
  below allows shorts only.
- **Entry:** long when price trades above the previous day's high, short when it
  trades below the previous day's low.
- **Stop:** the lowest low (long) or highest high (short) of the last 20 closed
  hourly candles.
- **Size and target:** $35 / stop distance, target at twice the stop distance.
  Costs come on top of the $35.
- **Skip** if the stop is closer than 0.7% to the entry.
- **News:** no entry in the 30 minutes before high-impact US data. The bot works
  in whole hours, so the entire hour containing that window is skipped.
- **Limits:** at most $70 at risk at once, no new trades after two losses in a
  day, everything closed by day's end.

Added by the bot: one entry per symbol per day, and no entry whose stop could
reach the daily or overall loss limit.

Coins traded: BTC, BNB, DOGE, TRX and SUI. Gold is off by default because it lost
money in backtests. Adding `PAXG-USD` (a gold token, which can differ from other
gold prices) to `symbols` turns it on with its own rules: entries only from 6 AM
to 2 PM Phoenix time, a 0.42% minimum stop, and no entry before Fed or ECB events.

## Settings

Copy `config.example.json` to `config.json`, edit it, and pass
`--config cryptobot/config.json` before the command. All settings and defaults
are in `config.py`. Set `notify_url` to a private [ntfy](https://ntfy.sh) topic
to get tickets on your phone.

## Slippage decides the result

Backtest from December 2023 to November 2026, 0.02% fee per side:

| Slippage per side | Net result |
|---|---|
| 0% | +$4,535 |
| 0.05% (default) | +$1,560 |
| 0.10% | -$1,367 |

Break-even is between 0.07% and 0.08%, so compare real fills with ticket prices.

## Limits of the simulation

- The news rule is not applied in backtests; there is no historical calendar.
- Tickets use Kraken spot prices. Other markets differ slightly, so check levels
  against your own chart.
- Funding fees are not modelled, and fees and slippage are estimates.
- When one bar touches both stop and target, the stop is assumed to come first.
- A good backtest does not mean future profit.
