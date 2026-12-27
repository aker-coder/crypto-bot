import { ShieldAlert } from 'lucide-react';
import { formatDateTime, formatPrice, formatSignedPct, formatSignedUsd } from '../lib/format';
import type { OpenPosition } from '../types/trading';

interface PositionsPanelProps {
  positions: OpenPosition[];
  onSelectSymbol?: (symbol: string) => void;
}

export function PositionsPanel({ positions, onSelectSymbol }: PositionsPanelProps) {
  return (
    <div className="rounded-xl border border-zinc-800/90 bg-zinc-900/60 p-3.5">
      <div className="flex items-center justify-between mb-3">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-300">
          即時持倉部位 (Open Positions)
        </h3>
        <span className="rounded-full bg-zinc-800 px-2 py-0.5 text-[11px] font-mono tabular-nums text-zinc-300">
          {positions.length} 筆持倉
        </span>
      </div>

      {positions.length === 0 ? (
        <div className="rounded-lg border border-dashed border-zinc-800 bg-zinc-950/50 py-7 text-center text-xs text-zinc-500">
          目前空手等待 4H 收盤訊號（EMA100 + RSI14 + ADX14）
        </div>
      ) : (
        <div className="space-y-2.5">
          {positions.map((pos) => {
            const isLong = pos.side === 'LONG';
            const pnlPositive = pos.unrealized_pnl >= 0;
            const trailActive =
              pos.current_sl !== null &&
              ((isLong && pos.current_sl > pos.entry_price) ||
                (!isLong && pos.current_sl < pos.entry_price));

            return (
              <div
                key={pos.id}
                onClick={() => onSelectSymbol?.(pos.symbol)}
                className="cursor-pointer rounded-lg border border-zinc-800 bg-zinc-950/80 p-3 hover:border-zinc-700 transition-colors"
              >
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-bold text-zinc-100">{pos.symbol}</span>
                    <span
                      className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                        isLong
                          ? 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/30'
                          : 'bg-rose-500/15 text-rose-400 border border-rose-500/30'
                      }`}
                    >
                      {pos.side}
                    </span>
                    {trailActive && (
                      <span className="rounded bg-sky-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-sky-400">
                        已鎖利移動止損
                      </span>
                    )}
                  </div>

                  <div className="text-right font-mono tabular-nums">
                    <div
                      className={`text-sm font-bold ${
                        pnlPositive ? 'text-emerald-400' : 'text-rose-400'
                      }`}
                    >
                      {formatSignedUsd(pos.unrealized_pnl)}
                    </div>
                    <div
                      className={`text-[11px] ${
                        pnlPositive ? 'text-emerald-400/80' : 'text-rose-400/80'
                      }`}
                    >
                      {formatSignedPct(pos.unrealized_pnl_pct)}
                    </div>
                  </div>
                </div>

                <div className="mt-2.5 grid grid-cols-3 gap-2 text-[11px] font-mono tabular-nums">
                  <div>
                    <div className="text-zinc-500">開倉均價</div>
                    <div className="text-zinc-200 font-medium">${formatPrice(pos.entry_price)}</div>
                  </div>
                  <div>
                    <div className="text-zinc-500">最新現價</div>
                    <div className="text-zinc-100 font-semibold">${formatPrice(pos.mark_price)}</div>
                  </div>
                  <div>
                    <div className="text-zinc-500">數量 (Size)</div>
                    <div className="text-zinc-200">{pos.size.toFixed(4)}</div>
                  </div>
                </div>

                <div className="mt-2 flex items-center justify-between border-t border-zinc-800/80 pt-2 text-[11px] font-mono tabular-nums text-zinc-400">
                  <div className="flex items-center gap-1.5">
                    <ShieldAlert className="h-3.5 w-3.5 text-amber-400" />
                    <span>
                      目前止損:{' '}
                      <strong className="text-amber-300">${formatPrice(pos.current_sl)}</strong>
                    </span>
                  </div>
                  <span>{formatDateTime(pos.opened_at)}</span>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
