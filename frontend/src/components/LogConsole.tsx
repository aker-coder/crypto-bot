import { useEffect, useRef } from 'react';
import { Terminal } from 'lucide-react';
import { formatTimeOnly } from '../lib/format';
import type { SystemLog } from '../types/trading';

interface LogConsoleProps {
  logs: SystemLog[];
  maxHeightClass?: string;
}

export function LogConsole({ logs, maxHeightClass = 'max-h-[240px]' }: LogConsoleProps) {
  const bottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [logs.length]);

  const levelColor = (level: string, eventType: string) => {
    if (level === 'ERROR' || eventType === 'KILL_SWITCH') return 'text-rose-400';
    if (level === 'WARNING' || eventType === 'CIRCUIT_BREAKER') return 'text-amber-400';
    if (eventType === 'ORDER_OPEN' || eventType === 'ORDER_CLOSE') return 'text-emerald-400';
    if (eventType === 'SIGNAL' || eventType === 'TRAILING_UPDATE') return 'text-sky-400';
    return 'text-zinc-400';
  };

  return (
    <div className="rounded-xl border border-zinc-800/90 bg-zinc-950 p-3.5">
      <div className="flex items-center justify-between mb-2">
        <div className="flex items-center gap-1.5">
          <Terminal className="h-3.5 w-3.5 text-emerald-400" />
          <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-300">
            即時引擎日誌 (Engine Console)
          </h3>
        </div>
        <span className="text-[10px] font-mono tabular-nums text-zinc-500">
          {logs.length} events
        </span>
      </div>

      <div
        className={`overflow-y-auto rounded-lg border border-zinc-900 bg-black/60 p-2.5 font-mono text-[11px] leading-relaxed space-y-1 ${maxHeightClass}`}
      >
        {logs.length === 0 ? (
          <div className="text-zinc-600 py-4 text-center">等待引擎事件推播...</div>
        ) : (
          logs.map((log, idx) => (
            <div key={`${log.id}-${log.timestamp}-${idx}`} className="flex items-start gap-2">
              <span className="text-zinc-500 tabular-nums shrink-0">
                {formatTimeOnly(log.timestamp)}
              </span>
              <span
                className={`font-semibold shrink-0 ${levelColor(log.level, log.event_type)}`}
              >
                [{log.event_type}]
              </span>
              <span className="text-zinc-200 break-words min-w-0">
                {log.symbol ? <strong className="text-zinc-100">{log.symbol} </strong> : null}
                {log.message}
              </span>
            </div>
          ))
        )}
        <div ref={bottomRef} />
      </div>
    </div>
  );
}
