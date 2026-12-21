# mlproject

This project now includes a small PySpark helper for reading SAS files.

## Install

```bash
pip install -e .
```

## Usage

```python
from pyspark.sql import SparkSession
from mlproject import read_sas_with_metadata

spark = SparkSession.builder.getOrCreate()

df = read_sas_with_metadata(
    spark,
    "data/source.sas7bdat",
    meta_path="data/source.meta.json",
)
```

## Metadata file

If `meta_path` is provided, the reader uses it automatically. JSON is supported
out of the box, and YAML is supported when `PyYAML` is installed.

Example:

```json
{
  "read_options": {
    "format": "sas7bdat",
    "encoding": "utf-8"
  },
  "column_names": ["customer_id", "signup_dt", "is_active"],
  "schema": [
    {"name": "customer_id", "type": "long", "nullable": false},
    {"name": "signup_dt", "type": "timestamp", "nullable": true},
    {"name": "is_active", "type": "boolean", "nullable": true}
  ],
  "rename_columns": {
    "signup_dt": "signup_at"
  },
  "casts": {
    "signup_at": "timestamp"
  }
}
```

## Notes

- The implementation uses `pandas.read_sas(...)` first, then converts the
  result to a PySpark DataFrame.
- Direct function keyword arguments override `read_options` found in metadata.

## Trading bot (paper trading only)

`mlproject.tradingbot` is a small US stock/ETF bot. It backtests a strategy on
historical bars, then runs the same strategy against an **Alpaca paper account**.
It cannot place real-money orders: the broker is hard-wired to Alpaca's paper
endpoint, and the config refuses `api_key`, `paper` or `live` settings.

> Educational software, not financial advice. A good backtest does not mean the
> strategy will make money, and you should never trade money you can't lose.

### Setup

```bash
pip install -e ".[trading,dev]"
cp examples/bot.example.yaml bot.yaml          # edit symbols, windows, limits
cp .env.example .env                           # add your Alpaca PAPER keys
set -a; . ./.env; set +a                       # exports ALPACA_API_KEY / ALPACA_SECRET_KEY
```

Get paper keys at <https://app.alpaca.markets> (switch to the Paper account, then API keys).

### Backtest

```bash
# Offline, using the synthetic sample data (tickers AAA, BBB):
python -m mlproject.tradingbot backtest --config bot.yaml \
    --csv tests/tradingbot/fixtures/sample_bars.csv --symbols AAA,BBB --out backtest_out

# Real history from Alpaca (needs keys):
python -m mlproject.tradingbot backtest --config bot.yaml --start 2018-01-01 --out backtest_out
```

It prints total return, CAGR, Sharpe, max drawdown, exposure, trade count and win
rate next to an equal-weight buy-and-hold benchmark. With `--out` it also writes
`equity_curve.csv`, `equity_curve.png` and `trades.csv`. Signals are applied on
the next bar (no look-ahead), and commission and slippage come from the config.
The benchmark is fully invested, while the strategy holds at most
`position_pct` per symbol, so compare drawdowns as well as returns.

### Paper trading

```bash
python -m mlproject.tradingbot paper --config bot.yaml --dry-run   # show orders, send nothing
python -m mlproject.tradingbot paper --config bot.yaml             # send to the paper account
```

Each run:

1. Fetches recent bars.
2. Computes the latest signal per symbol.
3. Buys `position_pct` of equity when the signal turns long, and sells the whole position when it turns flat.
4. Leaves existing positions alone otherwise.

Sells go before buys. Every run is appended to `logs/runs.jsonl`.

Before any order goes out, these risk guards apply:

- No trading while the market is closed.
- Trading stops for the day after a `max_daily_loss_pct` drop from yesterday's close.
- Each symbol is capped at `max_position_pct` of equity.
- At most `max_orders_per_run` orders go out per run.
- Client order ids are unique per symbol, day and side, so a repeated run can't double-buy.

For daily bars, schedule it shortly before the close. The cron example below assumes the server clock is US/Eastern:

```cron
45 15 * * 1-5  cd /path/to/mlproject && set -a && . ./.env && set +a && python -m mlproject.tradingbot paper --config bot.yaml >> logs/cron.log 2>&1
```

### Live analysis dashboard

A read-only web app that shows each symbol's price chart with both moving averages,
buy/sell crossover markers, volume, the current signal, and how close the averages
are to crossing. It refreshes on its own. It never places orders.

```bash
pip install -e ".[dashboard]"
set -a; . ./.env; set +a                       # Alpaca keys, for live data
python -m mlproject.tradingbot dashboard --config bot.yaml   # opens http://localhost:8501
```

Change symbols, bar size (1Day down to 1Min), SMA windows, history and refresh
rate in the sidebar. Without Alpaca keys, choose **Sample data (replay)**: it feeds
the bundled synthetic data in one bar per refresh, so you can watch signals
change offline. On the free IEX feed, today's bar is still forming during market
hours, so the current signal can flip before the close.

### Adding a strategy

Subclass `mlproject.tradingbot.strategy.Strategy` and implement
`generate_signals(bars) -> Series` of 1 (long) / 0 (flat). The value at bar t may
use data up to bar t only. Register it in `STRATEGIES`, then set `strategy.name` in the config.

### Tests

```bash
pytest tests/tradingbot -q
```
