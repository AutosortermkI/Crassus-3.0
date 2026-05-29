#!/usr/bin/env python3
"""Run a backtest from real local CSV inputs.

Usage:
    python run_backtest.py --bars-csv data/bars.csv --signals-csv data/signals.csv
    python run_backtest.py --bars-csv data/bars.csv --signals-csv data/signals.csv --capital 50000
"""

import argparse

from backtesting import (
    Engine,
    load_bars_csv,
    load_signals_csv,
    generate_report,
    compute_metrics,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run a backtest from local bars and signal CSV files"
    )
    parser.add_argument("--bars-csv", required=True, help="CSV file containing OHLCV bars")
    parser.add_argument("--signals-csv", required=True, help="CSV file containing real trade signals")
    parser.add_argument(
        "--ticker",
        default="",
        help="Default ticker for bars CSV rows that do not include a ticker column",
    )
    parser.add_argument("--capital", type=float, default=100_000, help="Starting capital (default: 100000)")
    parser.add_argument("--qty", type=int, default=10, help="Shares per stock trade (default: 10)")
    parser.add_argument("--risk", type=float, default=50, help="Max dollar risk per options trade (default: 50)")
    parser.add_argument("--slippage", type=float, default=0.0, help="Slippage %% (default: 0)")
    parser.add_argument("--commission", type=float, default=0.0, help="Commission per trade (default: 0)")
    args = parser.parse_args()

    print(f"Loading bars from {args.bars_csv}...")
    bars = load_bars_csv(args.bars_csv, ticker=args.ticker)
    print(f"  Got {len(bars)} bars\n")

    if not bars:
        print("No bars loaded. Check the bars CSV and try again.")
        return

    print(f"Loading signals from {args.signals_csv}...")
    signals = load_signals_csv(args.signals_csv)
    print(f"  Got {len(signals)} signals\n")

    if not signals:
        print("No signals loaded. Check the signals CSV and try again.")
        return

    engine = Engine(
        initial_capital=args.capital,
        default_stock_qty=args.qty,
        max_dollar_risk=args.risk,
        slippage_pct=args.slippage,
        commission_per_trade=args.commission,
    )

    result = engine.run(bars, signals)
    metrics = compute_metrics(result)
    print(generate_report(result, metrics))

    # Quick summary at the bottom
    print("\n--- Quick Summary ---")
    first_ts = bars[0].timestamp.isoformat()
    last_ts = bars[-1].timestamp.isoformat()
    print(f"  Bars CSV:       {args.bars_csv}")
    print(f"  Signals CSV:    {args.signals_csv}")
    print(f"  Period:         {first_ts} -> {last_ts}")
    print(f"  Bars:           {result.bars_processed}")
    print(f"  Signals:        {result.signals_processed} processed, {result.signals_skipped} skipped")
    print(f"  Trades:         {metrics.total_trades}")
    print(f"  Win rate:       {metrics.win_rate:.1f}%")
    print(f"  Total P&L:     ${metrics.total_pnl:,.2f}")
    print(f"  Total return:   {metrics.total_return_pct:.2f}%")
    print(f"  Sharpe ratio:   {metrics.sharpe_ratio:.3f}")
    print(f"  Max drawdown:   {metrics.drawdown.max_drawdown_pct:.2f}%")
    print(f"  Open positions: {len(result.open_positions)}")


if __name__ == "__main__":
    main()
