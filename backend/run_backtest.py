from __future__ import annotations

import argparse
import asyncio
import logging
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

# Allow running directly as `python backend/run_backtest.py` or `cd backend && python run_backtest.py`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd

from backend.brokers.backtest_broker import BacktestBroker
from backend.config import settings
from backend.core.data_feed import DataFeed
from backend.core.models import BacktestResult, Candle, ClosedTrade
from backend.core.risk_manager import RiskManager
from backend.strategies.base import BaseStrategy
from backend.strategies.ema_rsi_atr import EmaRsiAtrStrategy


def _fmt_ts(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _fmt_ratio(val: float) -> str:
    return "INF" if math.isinf(val) else f"{val:.2f}"


def _count_exit(trades: list[ClosedTrade], reason: str) -> int:
    return sum(1 for t in trades if t.exit_reason == reason)


def _compute_max_drawdown_pct(equity_curve: list[tuple[int, float]], initial_capital: float) -> float:
    if not equity_curve:
        return 0.0
    peak = initial_capital
    max_dd = 0.0
    for _, equity in equity_curve:
        if equity > peak:
            peak = equity
        if peak > 0:
            dd = (peak - equity) / peak
            if dd > max_dd:
                max_dd = dd
    return max_dd * 100.0


async def execute_portfolio_backtest(
    datasets: dict[str, pd.DataFrame],
    strategy: BaseStrategy,
    broker: BacktestBroker,
    risk_manager: RiskManager,
    timeframe: str,
    label: str,
) -> BacktestResult:
    """
    Synchronized timestamp-by-timestamp backtest engine supporting both Single-Symbol
    and Multi-Symbol Shared-Equity Portfolio simulations with strict Zero Look-ahead Bias.
    """
    valid_datasets = {sym: df for sym, df in datasets.items() if not df.empty}
    if not valid_datasets:
        raise ValueError("Cannot run backtest: no non-empty symbol datasets provided.")

    symbols = list(valid_datasets.keys())

    # Precompute strictly causal indicators (`adjust=False`) per symbol
    ind_map: dict[str, pd.DataFrame] = {}
    records_map: dict[str, list[dict]] = {}
    ts_to_idx: dict[str, dict[int, int]] = {}

    for sym, df in valid_datasets.items():
        df_sym = df.copy()
        df_sym["symbol"] = sym
        df_ind = strategy.calculate_indicators(df_sym)
        recs = df_ind.to_dict("records")
        ind_map[sym] = df_ind
        records_map[sym] = recs
        ts_to_idx[sym] = {int(r["timestamp"]): idx for idx, r in enumerate(recs)}

    all_timestamps = sorted(set().union(*(ts_to_idx[sym].keys() for sym in symbols)))

    for ts in all_timestamps:
        # Phase 1: Update synchronized mark prices & evaluate intrabar SL / Trailing Stop exits
        active_rows: list[tuple[str, int, dict]] = []
        for sym in symbols:
            idx = ts_to_idx[sym].get(ts)
            if idx is not None:
                row = records_map[sym][idx]
                active_rows.append((sym, idx, row))
                broker.update_mark_price(sym, float(row["close"]), ts)

        closed_at_ts: list[ClosedTrade] = []
        for sym, _, row in active_rows:
            candle = Candle(
                symbol=sym,
                timestamp=ts,
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row["volume"]),
                is_closed=True,
            )
            raw_atr = row.get("atr_14")
            curr_atr = float(raw_atr) if (raw_atr is not None and not pd.isna(raw_atr)) else None
            closed_at_ts.extend(broker.process_candle(candle, curr_atr=curr_atr))

        for trade in closed_at_ts:
            risk_manager.record_trade_pnl(
                net_pnl=trade.net_pnl,
                timestamp_ms=ts,
                current_equity=broker.get_equity(),
            )

        # Phase 2: Snapshot synchronized portfolio mark-to-market equity at bar close
        broker.record_portfolio_equity(ts)

        # Phase 3: Evaluate signals on closed candles up to `ts` (max 1 pos/symbol, max N total)
        for sym, idx, _ in active_rows:
            if idx < 1:
                continue
            if broker.has_open_position(sym):
                continue

            open_count = len(await broker.get_positions())
            if open_count >= risk_manager.max_concurrent_positions:
                break

            window_df = ind_map[sym].iloc[max(0, idx - 2) : idx + 1]
            signal = strategy.generate_signal(window_df)

            if signal.action in ("BUY", "SELL"):
                eq_now = broker.get_equity()
                allowed, _ = risk_manager.can_open_position(
                    timestamp_ms=ts,
                    current_equity=eq_now,
                    open_positions_count=open_count,
                )
                if not allowed:
                    continue
                size = risk_manager.calculate_position_size(signal, eq_now)
                if size > 0:
                    await broker.place_order(signal, size)

    trades = broker.closed_trades
    total_trades = len(trades)
    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl <= 0]

    gross_profit = sum(t.net_pnl for t in wins)
    gross_loss = abs(sum(t.net_pnl for t in losses))

    win_rate_pct = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0
    if gross_loss > 0:
        profit_factor = gross_profit / gross_loss
    elif gross_profit > 0:
        profit_factor = math.inf
    else:
        profit_factor = 0.0

    avg_win = (gross_profit / len(wins)) if wins else 0.0
    avg_loss = (sum(t.net_pnl for t in losses) / len(losses)) if losses else 0.0
    if abs(avg_loss) > 0:
        realized_rr = avg_win / abs(avg_loss)
    elif avg_win > 0:
        realized_rr = math.inf
    else:
        realized_rr = 0.0

    max_single_win = max((t.net_pnl for t in wins), default=0.0)

    final_equity = broker.get_equity()
    total_return_pct = ((final_equity - broker.initial_capital) / broker.initial_capital) * 100.0
    max_dd_pct = _compute_max_drawdown_pct(broker.equity_curve, broker.initial_capital)
    if max_dd_pct > 0:
        return_mdd_ratio = total_return_pct / max_dd_pct
    elif total_return_pct > 0:
        return_mdd_ratio = math.inf
    else:
        return_mdd_ratio = 0.0

    total_fees = sum(t.fees for t in trades) + sum(p.entry_fee for p in await broker.get_positions())
    symbol_desc = symbols[0] if len(symbols) == 1 else f"PORTFOLIO({len(symbols)})"

    return BacktestResult(
        strategy_name=label,
        symbol=symbol_desc,
        timeframe=timeframe,
        start_timestamp=all_timestamps[0],
        end_timestamp=all_timestamps[-1],
        initial_capital=broker.initial_capital,
        final_equity=final_equity,
        total_return_pct=total_return_pct,
        win_rate_pct=win_rate_pct,
        profit_factor=profit_factor,
        max_drawdown_pct=max_dd_pct,
        return_mdd_ratio=return_mdd_ratio,
        total_trades=total_trades,
        winning_trades=len(wins),
        losing_trades=len(losses),
        avg_win=avg_win,
        avg_loss=avg_loss,
        realized_rr=realized_rr,
        max_single_win=max_single_win,
        total_fees=total_fees,
        circuit_breaker_halts=risk_manager.circuit_breaker_trigger_count,
        trades=trades,
    )


def _print_table_1_single_symbols(
    results_4h: dict[str, BacktestResult],
    results_1h: dict[str, BacktestResult],
    symbols: list[str],
) -> None:
    w = 118
    print("\n" + "=" * w)
    print("  TABLE 1: INDIVIDUAL SYMBOL PERFORMANCE COMPARISON (V4-EMA100 | 4h vs 1h | $10,000 Initial Each)")
    print("=" * w)
    header = (
        f"  {'Symbol':<10} {'TF':<4} | {'Final Equity':>13} | {'Return (%)':>10} | "
        f"{'Max DD (%)':>10} | {'Ret/MDD':>7} | {'Win Rate':>16} | {'PF':>6} | "
        f"{'Trades':>6} | {'Fees Paid':>10}"
    )
    print(header)
    print("-" * w)

    for idx, sym in enumerate(symbols):
        for tf, res_map in (("4h", results_4h), ("1h", results_1h)):
            r = res_map.get(sym)
            if r is None:
                continue
            wr_str = f"{r.win_rate_pct:5.1f}% ({r.winning_trades}W/{r.losing_trades}L)"
            print(
                f"  {sym:<10} {tf:<4} | ${r.final_equity:>12,.2f} | {r.total_return_pct:>+9.2f}% | "
                f"{r.max_drawdown_pct:>9.2f}% | {_fmt_ratio(r.return_mdd_ratio):>7} | "
                f"{wr_str:>16} | {_fmt_ratio(r.profit_factor):>6} | "
                f"{r.total_trades:>6} | ${r.total_fees:>9,.2f}"
            )
        if idx < len(symbols) - 1:
            print("  " + "." * (w - 2))
    print("=" * w)


def _print_table_2_portfolio(
    port_4h: BacktestResult,
    port_1h: BacktestResult,
    symbols: list[str],
    bar_counts: dict[str, int],
    max_concurrent: int,
    risk_per_trade: float,
    daily_max_loss: float,
    sample_size: int = 10,
) -> None:
    results = [port_4h, port_1h]
    col_w = 28
    label_w = 28
    total_w = 2 + label_w + len(results) * (col_w + 3)

    def _row(label: str, fn) -> tuple[str, list[str]]:
        return label, [fn(r) for r in results]

    rows: list[tuple[str, list[str]]] = [
        _row("Timeframe (Aligned Bars)", lambda r: f"{r.timeframe} ({bar_counts.get(r.timeframe, 0):,})"),
        _row("Universe", lambda _: ", ".join(s.split("/")[0] for s in symbols)),
        _row("Initial Shared Capital", lambda r: f"${r.initial_capital:,.2f}"),
        _row("Final Equity", lambda r: f"${r.final_equity:,.2f}"),
        _row("Net Profit ($)", lambda r: f"${(r.final_equity - r.initial_capital):+,.2f}"),
        _row("Total Return (%)", lambda r: f"{r.total_return_pct:+.2f}%"),
        _row("Max Drawdown (%)", lambda r: f"{r.max_drawdown_pct:.2f}%"),
        _row("Return / MDD", lambda r: _fmt_ratio(r.return_mdd_ratio)),
        _row("Win Rate", lambda r: f"{r.win_rate_pct:.2f}% ({r.winning_trades}W/{r.losing_trades}L)"),
        _row("Profit Factor", lambda r: _fmt_ratio(r.profit_factor)),
        _row("Total Trades", lambda r: f"{r.total_trades}"),
        _row("Avg Win ($)", lambda r: f"${r.avg_win:+,.2f}"),
        _row("Avg Loss ($)", lambda r: f"${r.avg_loss:+,.2f}"),
        _row("Realized R:R (AvgW/|AvgL|)", lambda r: _fmt_ratio(r.realized_rr)),
        _row("Max Single Win ($)", lambda r: f"${r.max_single_win:+,.2f}"),
        _row(
            "Exits (TP/TRAIL/SL)",
            lambda r: (
                f"{_count_exit(r.trades, 'TAKE_PROFIT')}/"
                f"{_count_exit(r.trades, 'TRAILING_STOP')}/"
                f"{_count_exit(r.trades, 'STOP_LOSS')}"
            ),
        ),
        _row("Total Fees Paid", lambda r: f"${r.total_fees:,.2f}"),
        _row("Circuit Breaker Days", lambda r: f"{r.circuit_breaker_halts}"),
    ]

    # Per-symbol PnL breakdown inside shared portfolio
    for sym in symbols:
        def _sym_summary(r: BacktestResult, s: str = sym) -> str:
            st = [t for t in r.trades if t.symbol == s]
            pnl = sum(t.net_pnl for t in st)
            return f"{len(st):>3} trades | ${pnl:+,.2f}"

        rows.append(_row(f"  -> {sym} Contribution", _sym_summary))

    print("\n" + "=" * total_w)
    print("  TABLE 2: 4-SYMBOL SHARED EQUITY PORTFOLIO COMPARISON (Portfolio 4h vs Portfolio 1h)")
    print("=" * total_w)
    print(f"  Period (UTC)         : {_fmt_ts(port_4h.start_timestamp)} -> {_fmt_ts(port_4h.end_timestamp)}")
    print(
        f"  Strategy Baseline    : V4-EMA100 (EMA {settings.ema_period} + RSI {settings.rsi_period} [40/60] + "
        f"ADX({settings.adx_period})>={settings.adx_threshold:g} | SL={settings.atr_sl_multiplier:g}xATR, "
        f"Trail={settings.atr_trail_multiplier:g}xATR)"
    )
    print(
        f"  Portfolio Risk Rules : {risk_per_trade * 100:.1f}% risk/trade | "
        f"{daily_max_loss * 100:.1f}% daily circuit breaker | "
        f"max_concurrent_positions={max_concurrent} | "
        f"{settings.taker_fee_rate * 100:.2f}% fee + {settings.slippage_rate * 100:.2f}% slippage/side"
    )
    print("-" * total_w)
    print(f"  {'Metric':<{label_w}}" + "".join(f" | {r.strategy_name:>{col_w}}" for r in results))
    print("-" * total_w)
    for label, vals in rows:
        print(f"  {label:<{label_w}}" + "".join(f" | {v:>{col_w}}" for v in vals))
    print("=" * total_w)

    _print_portfolio_trade_sample(port_4h, sample_size=sample_size)


def _print_portfolio_trade_sample(result: BacktestResult, sample_size: int = 10) -> None:
    if sample_size <= 0 or not result.trades:
        return
    sample = result.trades[-sample_size:]
    print(f"\n  SAMPLE TRADE LOG - {result.strategy_name} (Latest {len(sample)} of {result.total_trades} trades):")
    header = (
        f"  {'ID':<12} {'Symbol':<10} {'Side':<6} {'Opened (UTC)':<17} {'Closed (UTC)':<17} "
        f"{'Entry':>10} {'Exit':>10} {'Net PnL':>11} {'Exit Reason':<14}"
    )
    print("  " + "-" * 115)
    print(header)
    print("  " + "-" * 115)
    for t in sample:
        print(
            f"  {t.id:<12} {t.symbol:<10} {t.side:<6} {_fmt_ts(t.opened_at):<17} {_fmt_ts(t.closed_at):<17} "
            f"{t.entry_price:>10.2f} {t.exit_price:>10.2f} "
            f"{t.net_pnl:>+11.2f} {t.exit_reason:<14}"
        )
    print("  " + "-" * 115)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Multi-Symbol & Multi-Timeframe V4-EMA100 Backtest Suite")
    parser.add_argument("--exchange", type=str, default=settings.exchange_id, help="CCXT exchange ID (default: binance)")
    parser.add_argument(
        "--symbols",
        type=str,
        nargs="+",
        default=list(settings.default_symbols),
        help="Target symbols (default: BTC/USDT ETH/USDT SOL/USDT BNB/USDT)",
    )
    parser.add_argument("--days", type=int, default=730, help="Historical lookback in days (default: 730 = 2 years)")
    parser.add_argument(
        "--cache-format",
        type=str,
        choices=["parquet", "csv"],
        default="parquet",
        help="Local cache format (parquet or csv)",
    )
    parser.add_argument("--capital", type=float, default=settings.initial_capital, help="Initial capital in USDT")
    parser.add_argument(
        "--risk-per-trade",
        type=float,
        default=settings.risk_per_trade,
        help="Risk per trade fraction (default: 0.03 = 3.0%%)",
    )
    parser.add_argument(
        "--daily-max-loss",
        type=float,
        default=settings.max_daily_loss_pct,
        help="Daily max drawdown circuit breaker fraction (default: 0.06 = 6.0%%)",
    )
    parser.add_argument(
        "--max-positions",
        type=int,
        default=settings.max_concurrent_positions,
        help="Max concurrent open positions in portfolio mode (default: 3)",
    )
    parser.add_argument("--sample-trades", type=int, default=10, help="Number of sample portfolio trades to display")
    parser.add_argument("--refresh", action="store_true", help="Force re-download historical data from exchange")
    return parser.parse_args()


async def _run_full_suite(
    data_4h: dict[str, pd.DataFrame],
    data_1h: dict[str, pd.DataFrame],
    symbols: list[str],
    args: argparse.Namespace,
) -> tuple[dict[str, BacktestResult], dict[str, BacktestResult], BacktestResult, BacktestResult]:
    strategy = EmaRsiAtrStrategy()

    # 1. Single-symbol independent runs (4h and 1h)
    single_4h: dict[str, BacktestResult] = {}
    single_1h: dict[str, BacktestResult] = {}

    for sym in symbols:
        if sym in data_4h:
            risk = RiskManager(
                risk_per_trade=args.risk_per_trade,
                max_daily_loss_pct=args.daily_max_loss,
                max_concurrent_positions=1,
            )
            broker = BacktestBroker(
                symbol=sym,
                initial_capital=args.capital,
                max_concurrent_positions=1,
            )
            single_4h[sym] = await execute_portfolio_backtest(
                datasets={sym: data_4h[sym]},
                strategy=strategy,
                broker=broker,
                risk_manager=risk,
                timeframe="4h",
                label=f"{sym} (4h)",
            )

        if sym in data_1h:
            risk = RiskManager(
                risk_per_trade=args.risk_per_trade,
                max_daily_loss_pct=args.daily_max_loss,
                max_concurrent_positions=1,
            )
            broker = BacktestBroker(
                symbol=sym,
                initial_capital=args.capital,
                max_concurrent_positions=1,
            )
            single_1h[sym] = await execute_portfolio_backtest(
                datasets={sym: data_1h[sym]},
                strategy=strategy,
                broker=broker,
                risk_manager=risk,
                timeframe="1h",
                label=f"{sym} (1h)",
            )

    # 2. 4-Symbol Shared Equity Portfolio runs (4h vs 1h)
    port_4h_risk = RiskManager(
        risk_per_trade=args.risk_per_trade,
        max_daily_loss_pct=args.daily_max_loss,
        max_concurrent_positions=args.max_positions,
    )
    port_4h_broker = BacktestBroker(
        initial_capital=args.capital,
        max_concurrent_positions=args.max_positions,
    )
    port_4h = await execute_portfolio_backtest(
        datasets=data_4h,
        strategy=strategy,
        broker=port_4h_broker,
        risk_manager=port_4h_risk,
        timeframe="4h",
        label="4-Coin Portfolio (4h)",
    )

    port_1h_risk = RiskManager(
        risk_per_trade=args.risk_per_trade,
        max_daily_loss_pct=args.daily_max_loss,
        max_concurrent_positions=args.max_positions,
    )
    port_1h_broker = BacktestBroker(
        initial_capital=args.capital,
        max_concurrent_positions=args.max_positions,
    )
    port_1h = await execute_portfolio_backtest(
        datasets=data_1h,
        strategy=strategy,
        broker=port_1h_broker,
        risk_manager=port_1h_risk,
        timeframe="1h",
        label="4-Coin Portfolio (1h)",
    )

    return single_4h, single_1h, port_4h, port_1h


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%H:%M:%S",
    )
    args = parse_args()

    feed = DataFeed(exchange_id=args.exchange)
    data_4h = feed.fetch_multi_historical_ohlcv(
        symbols=args.symbols,
        timeframe="4h",
        days=args.days,
        cache_format=args.cache_format,
        use_cache=True,
        force_refresh=args.refresh,
        align_timestamps=True,
    )
    data_1h = feed.fetch_multi_historical_ohlcv(
        symbols=args.symbols,
        timeframe="1h",
        days=args.days,
        cache_format=args.cache_format,
        use_cache=True,
        force_refresh=args.refresh,
        align_timestamps=True,
    )

    active_symbols = [s for s in args.symbols if s in data_4h or s in data_1h]
    if not active_symbols:
        raise RuntimeError("No historical OHLCV data available for any requested symbol.")

    single_4h, single_1h, port_4h, port_1h = asyncio.run(
        _run_full_suite(data_4h, data_1h, active_symbols, args)
    )

    _print_table_1_single_symbols(single_4h, single_1h, active_symbols)

    bar_counts = {
        "4h": max((len(df) for df in data_4h.values()), default=0),
        "1h": max((len(df) for df in data_1h.values()), default=0),
    }
    _print_table_2_portfolio(
        port_4h=port_4h,
        port_1h=port_1h,
        symbols=active_symbols,
        bar_counts=bar_counts,
        max_concurrent=args.max_positions,
        risk_per_trade=args.risk_per_trade,
        daily_max_loss=args.daily_max_loss,
        sample_size=args.sample_trades,
    )
    print()


if __name__ == "__main__":
    main()
