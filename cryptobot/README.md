# cryptobot

A rule-based crypto bot that backtests a strategy, then trades it on live
prices with pretend money. Every entry is also printed as an order ticket
(quantity, stop, take-profit) that can be placed by hand.

It is independent of Heretic, needs only Python 3.10+, and uses public market
data, so there are no API keys. **It cannot place real orders.**

Run from the repository root:

```sh
python3 -m cryptobot backtest --days 730    # test on past prices (Coinbase)
python3 -m cryptobot paper                  # paper trade live prices (Kraken)
python3 -m unittest cryptobot.test_cryptobot
```

Paper trading checks once per bar. State and a trade log (`paper_trades.csv`)
are kept in `cryptobot/data/`. Stop it any time and run it again to resume;
delete `paper_state.json` to start over, which you should also do after
changing settings.

## Rules it enforces

- The stop comes from the chart; size follows from it, so a stopped trade loses
  at most `risk_per_trade`, costs included (a price gap can lose more).
- Take-profit is `reward_ratio` times the stop distance.
- Trading stops for the day after `max_losses_per_day` losses. Open risk plus
  the day's losses never exceeds `max_open_risk` when a trade is planned.
- Everything is closed by day's end, in `day_timezone`.
- No entry is allowed if its stop could reach the daily or overall loss limit.

## Settings

Copy `config.example.json` to `config.json`, edit it, and pass
`--config cryptobot/config.json` before the command. All settings and defaults
are in `config.py`. Set `notify_url` to a private [ntfy](https://ntfy.sh) topic
to get tickets on your phone.

## Strategy

The bundled `breakout` rule goes long when a bar closes above the prior 20-bar
high and the 100-bar average (short is the mirror image), with the stop at the
10-bar low. **It is a placeholder and lost money in backtests.** To add your
own rule, see `strategy.py`.

## Limits of the simulation

- `PAXG-USD` (a gold token) stands in for gold; prices differ from other gold
  markets, so check ticket levels against your own chart.
- Funding fees are not modelled, and fees and slippage are estimates.
- When one bar touches both stop and target, the stop is assumed to come first.
- A good backtest does not mean future profit.
