import { formatDateTime, formatPrice, formatSignedUsd, formatUsd } from '../lib/format';
import type { TradeRecord } from '../types/trading';

interface TradesHistoryProps {
  trades: TradeRecord[];
}

export function TradesHistory({ trades }: TradesHistoryProps) {
  const closedTrades = trades.filter((t) => t.status === 'CLOSED');

  const exitBadgeClass = (reason: string | null) => {
    if (reason === 'TRAILING_STOP' || reason === 'TAKE_PROFIT') {
      return 'bg-sky-500/15 text-sky-300 border-sky-500/30';
    }
    if (reason === 'KILL_SWITCH') {
      return 'bg-rose-500/20 text-rose-300 border-rose-500/40';
    }
    return 'bg-zinc-800 text-zinc-300 border-zinc-700';
  };

  return (
    <div className="rounded-xl border border-zinc-800/90 bg-zinc-900/60 p-3.5 sm:p-4">
      <div className="flex items-center justify-between mb-3">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-300">
          歷史平倉紀錄 (Closed Trade History)
        </h3>
        <span className="rounded-full bg-zinc-800 px-2 py-0.5 text-[11px] font-mono tabular-nums text-zinc-300">
          共 {closedTrades.length} 筆
        </span>
      </div>

      {closedTrades.length === 0 ? (
        <div className="rounded-lg border border-dashed border-zinc-800 bg-zinc-950/50 py-8 text-center text-xs text-zinc-500">
          尚無已平倉歷史交易紀錄
        </div>
      ) : (
        <>
          {/* Mobile Card Layout (< md): Zero horizontal overflow */}
          <div className="space-y-2.5 md:hidden">
            {closedTrades.map((t) => {
              const isLong = t.side === 'LONG';
              const win = t.pnl > 0;
              return (
                <div
                  key={t.id}
                  className="rounded-lg border border-zinc-800 bg-zinc-950/80 p-3 space-y-2"
                >
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-bold text-zinc-100">{t.symbol}</span>
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                          isLong
                            ? 'bg-emerald-500/15 text-emerald-400'
                            : 'bg-rose-500/15 text-rose-400'
                        }`}
                      >
                        {t.side}
                      </span>
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-mono ${exitBadgeClass(
                          t.exit_reason
                        )}`}
                      >
                        {t.exit_reason || 'CLOSED'}
                      </span>
                    </div>
                    <span
                      className={`text-sm font-bold font-mono tabular-nums ${
                        win ? 'text-emerald-400' : 'text-rose-400'
                      }`}
                    >
                      {formatSignedUsd(t.pnl)}
                    </span>
                  </div>

                  <div className="grid grid-cols-3 gap-2 text-[11px] font-mono tabular-nums">
                    <div>
                      <div className="text-zinc-500">進場價</div>
                      <div className="text-zinc-200">${formatPrice(t.entry_price)}</div>
                    </div>
                    <div>
                      <div className="text-zinc-500">出場價</div>
                      <div className="text-zinc-200">${formatPrice(t.exit_price)}</div>
                    </div>
                    <div>
                      <div className="text-zinc-500">數量 / 手續費</div>
                      <div className="text-zinc-300">
                        {t.size.toFixed(4)} · {formatUsd(t.fee)}
                      </div>
                    </div>
                  </div>

                  <div className="flex items-center justify-between border-t border-zinc-800/70 pt-1.5 text-[10px] font-mono tabular-nums text-zinc-500">
                    <span>開: {formatDateTime(t.opened_at)}</span>
                    <span>平: {formatDateTime(t.closed_at)}</span>
                  </div>
                </div>
              );
            })}
          </div>

          {/* Desktop High-Density Table (md and up) */}
          <div className="hidden md:block overflow-x-auto">
            <table className="w-full text-left text-xs font-mono tabular-nums">
              <thead>
                <tr className="border-b border-zinc-800 text-[11px] text-zinc-400">
                  <th className="py-2 pr-3">#</th>
                  <th className="py-2 px-3">幣種</th>
                  <th className="py-2 px-3">方向</th>
                  <th className="py-2 px-3 text-right">進場價</th>
                  <th className="py-2 px-3 text-right">出場價</th>
                  <th className="py-2 px-3 text-right">數量</th>
                  <th className="py-2 px-3 text-right">手續費</th>
                  <th className="py-2 px-3 text-right">淨損益 (PnL)</th>
                  <th className="py-2 px-3">出場原因</th>
                  <th className="py-2 pl-3 text-right">平倉時間</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-800/60">
                {closedTrades.map((t) => {
                  const isLong = t.side === 'LONG';
                  const win = t.pnl > 0;
                  return (
                    <tr key={t.id} className="hover:bg-zinc-800/30 transition-colors">
                      <td className="py-2.5 pr-3 text-zinc-500">#{t.id}</td>
                      <td className="py-2.5 px-3 font-sans font-semibold text-zinc-100">
                        {t.symbol}
                      </td>
                      <td className="py-2.5 px-3">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                            isLong
                              ? 'bg-emerald-500/15 text-emerald-400'
                              : 'bg-rose-500/15 text-rose-400'
                          }`}
                        >
                          {t.side}
                        </span>
                      </td>
                      <td className="py-2.5 px-3 text-right text-zinc-200">
                        ${formatPrice(t.entry_price)}
                      </td>
                      <td className="py-2.5 px-3 text-right text-zinc-200">
                        ${formatPrice(t.exit_price)}
                      </td>
                      <td className="py-2.5 px-3 text-right text-zinc-300">{t.size.toFixed(4)}</td>
                      <td className="py-2.5 px-3 text-right text-zinc-400">{formatUsd(t.fee)}</td>
                      <td
                        className={`py-2.5 px-3 text-right font-bold ${
                          win ? 'text-emerald-400' : 'text-rose-400'
                        }`}
                      >
                        {formatSignedUsd(t.pnl)}
                      </td>
                      <td className="py-2.5 px-3">
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] ${exitBadgeClass(
                            t.exit_reason
                          )}`}
                        >
                          {t.exit_reason || 'CLOSED'}
                        </span>
                      </td>
                      <td className="py-2.5 pl-3 text-right text-zinc-400">
                        {formatDateTime(t.closed_at)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
