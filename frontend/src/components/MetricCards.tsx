import { Briefcase, DollarSign, Layers, TrendingUp } from 'lucide-react';
import { formatSignedPct, formatSignedUsd, formatUsd } from '../lib/format';
import type { EngineStatus } from '../types/trading';

interface MetricCardsProps {
  status: EngineStatus | null;
}

export function MetricCards({ status }: MetricCardsProps) {
  const totalEquity = status?.total_equity ?? 10_000;
  const balance = status?.balance ?? 10_000;
  const dailyPnl = status?.daily_pnl ?? 0;
  const dailyPnlPct = status?.daily_pnl_pct ?? 0;
  const unrealizedPnl = status?.unrealized_pnl ?? 0;
  const openCount = status?.open_positions_count ?? 0;
  const maxPos = status?.config?.max_concurrent_positions ?? 3;

  const pnlColor = (val: number) =>
    val > 0 ? 'text-emerald-400' : val < 0 ? 'text-rose-400' : 'text-zinc-200';

  return (
    <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
      {/* 1. Total Equity */}
      <div className="rounded-xl border border-zinc-800/90 bg-zinc-900/70 p-3.5 sm:p-4">
        <div className="flex items-center justify-between text-xs text-zinc-400">
          <span className="font-medium">總資產 (Total Equity)</span>
          <DollarSign className="h-4 w-4 text-sky-400" />
        </div>
        <div className="mt-2 text-lg sm:text-2xl font-bold font-mono tabular-nums text-zinc-50">
          {formatUsd(totalEquity)}
        </div>
        <div className="mt-1 text-[11px] font-mono tabular-nums text-zinc-400">
          可用餘額: {formatUsd(balance)}
        </div>
      </div>

      {/* 2. Daily PnL */}
      <div className="rounded-xl border border-zinc-800/90 bg-zinc-900/70 p-3.5 sm:p-4">
        <div className="flex items-center justify-between text-xs text-zinc-400">
          <span className="font-medium">今日損益 (Daily PnL)</span>
          <TrendingUp className="h-4 w-4 text-emerald-400" />
        </div>
        <div className={`mt-2 text-lg sm:text-2xl font-bold font-mono tabular-nums ${pnlColor(dailyPnl)}`}>
          {formatSignedUsd(dailyPnl)}
        </div>
        <div className="mt-1 flex items-center gap-1.5 text-[11px] font-mono tabular-nums">
          <span className={pnlColor(dailyPnlPct)}>{formatSignedPct(dailyPnlPct)}</span>
          {status?.circuit_breaker_active && (
            <span className="rounded bg-rose-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-rose-400">
              熔斷中
            </span>
          )}
        </div>
      </div>

      {/* 3. Unrealized PnL */}
      <div className="rounded-xl border border-zinc-800/90 bg-zinc-900/70 p-3.5 sm:p-4">
        <div className="flex items-center justify-between text-xs text-zinc-400">
          <span className="font-medium">未實現損益 (Floating)</span>
          <Briefcase className="h-4 w-4 text-amber-400" />
        </div>
        <div
          className={`mt-2 text-lg sm:text-2xl font-bold font-mono tabular-nums ${pnlColor(unrealizedPnl)}`}
        >
          {formatSignedUsd(unrealizedPnl)}
        </div>
        <div className="mt-1 text-[11px] font-mono tabular-nums text-zinc-400">
          已實現(今日): {formatSignedUsd(status?.daily_realized_pnl ?? 0)}
        </div>
      </div>

      {/* 4. Active Positions */}
      <div className="rounded-xl border border-zinc-800/90 bg-zinc-900/70 p-3.5 sm:p-4">
        <div className="flex items-center justify-between text-xs text-zinc-400">
          <span className="font-medium">目前持倉 (Positions)</span>
          <Layers className="h-4 w-4 text-violet-400" />
        </div>
        <div className="mt-2 flex items-baseline gap-1 font-mono tabular-nums">
          <span className="text-lg sm:text-2xl font-bold text-zinc-50">{openCount}</span>
          <span className="text-sm text-zinc-400">/ {maxPos} 倉</span>
        </div>
        <div className="mt-1 text-[11px] font-mono tabular-nums text-zinc-400">
          單筆風險: {((status?.config?.risk_per_trade ?? 0.02) * 100).toFixed(1)}%
        </div>
      </div>
    </div>
  );
}
