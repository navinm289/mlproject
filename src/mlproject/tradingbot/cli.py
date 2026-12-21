"""Command line: ``python -m mlproject.tradingbot {backtest,paper} ...``"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone

from .config import alpaca_credentials, load_config

DISCLAIMER = "Educational software. Paper trading only. Past backtest results do not predict future returns."


def _parse_date(text: str | None):
    if not text:
        return None
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def cmd_backtest(args) -> int:
    from .backtest import run_backtest
    from .data import AlpacaDataSource, CsvDataSource
    from .strategy import build_strategy

    cfg = load_config(args.config)
    if args.symbols:
        cfg.symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    start = _parse_date(args.start or cfg.backtest_start)
    end = _parse_date(args.end or cfg.backtest_end)
    if args.csv:
        source = CsvDataSource(args.csv)
    else:
        if start is None:
            print("Give --start (or backtest_start in the config) when fetching from Alpaca.",
                  file=sys.stderr)
            return 2
        source = AlpacaDataSource(*alpaca_credentials(), feed=cfg.data_feed)
    bars = source.get_bars(cfg.symbols, start, end, cfg.timeframe)
    strategy = build_strategy(cfg.strategy.name, cfg.strategy.params)
    result = run_backtest(
        bars, strategy,
        position_pct=cfg.effective_position_pct,
        initial_capital=cfg.initial_capital,
        commission_bps=cfg.commission_bps,
        slippage_bps=cfg.slippage_bps,
        timeframe=cfg.timeframe,
    )
    print(f"{strategy!r} on {', '.join(cfg.symbols)} | {cfg.effective_position_pct:.0%} of equity per symbol")
    print(result.summary())
    if args.out:
        for path in result.save(args.out):
            print(f"wrote {path}")
    print(DISCLAIMER)
    return 0


def cmd_paper(args) -> int:
    from .broker import PaperBroker
    from .data import AlpacaDataSource
    from .live import run_once

    cfg = load_config(args.config)
    key, secret = alpaca_credentials()
    report = run_once(cfg, PaperBroker(key, secret), AlpacaDataSource(key, secret, feed=cfg.data_feed),
                      dry_run=args.dry_run)
    print(f"equity ${report.equity:,.2f} | market {'open' if report.market_open else 'closed'}"
          f"{' | DRY RUN' if report.dry_run else ''}")
    if report.halted:
        print(f"halted: {report.halted}")
        return 0
    for sym, sig in report.signals.items():
        print(f"  {sym}: signal {sig:+d}")
    if not report.orders:
        print("  no orders needed")
    for o in report.orders:
        print(f"  {o.status:<9} {o.side:<4} {o.qty:>6} {o.symbol:<6} ~${o.price:,.2f} {o.detail}")
    return 1 if any(o.status == "error" for o in report.orders) else 0


def cmd_dashboard(args) -> int:
    import subprocess
    from pathlib import Path

    try:
        import streamlit  # noqa: F401
    except ImportError:
        print("Install the dashboard extra: pip install -e '.[dashboard]'", file=sys.stderr)
        return 2
    app = Path(__file__).with_name("dashboard.py")
    env = None
    if args.config:
        import os

        env = {**os.environ, "TRADINGBOT_CONFIG": str(Path(args.config).resolve())}
    cmd = [sys.executable, "-m", "streamlit", "run", str(app), "--server.port", str(args.port)]
    return subprocess.call(cmd, env=env)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m mlproject.tradingbot", description=DISCLAIMER)
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    bt = sub.add_parser("backtest", help="test the strategy on historical bars")
    bt.add_argument("--config", help="YAML/JSON config file")
    bt.add_argument("--csv", help="offline bars CSV (timestamp,symbol,open,high,low,close,volume)")
    bt.add_argument("--symbols", help="comma-separated tickers, overriding the config")
    bt.add_argument("--start", help="YYYY-MM-DD")
    bt.add_argument("--end", help="YYYY-MM-DD")
    bt.add_argument("--out", help="directory for equity_curve.csv/png and trades.csv")
    bt.set_defaults(func=cmd_backtest)

    pp = sub.add_parser("paper", help="run one trading pass on your Alpaca paper account")
    pp.add_argument("--config", help="YAML/JSON config file")
    pp.add_argument("--dry-run", action="store_true", help="compute and log orders without sending them")
    pp.set_defaults(func=cmd_paper)
    db = sub.add_parser("dashboard", help="open the live analysis web app (read-only)")
    db.add_argument("--config", help="YAML/JSON config used for default symbols and windows")
    db.add_argument("--port", type=int, default=8501)
    db.set_defaults(func=cmd_dashboard)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        return args.func(args)
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        if args.verbose:
            raise
        print(f"error: {exc}", file=sys.stderr)
        return 2
