import { Activity, OctagonAlert, WifiOff } from 'lucide-react';
import { formatPrice, formatTimeOnly } from '../lib/format';
import type { EngineStatus } from '../types/trading';

interface HeaderProps {
  status: EngineStatus | null;
  wsConnected: boolean;
  onOpenKillSwitch: () => void;
}

export function Header({ status, wsConnected, onOpenKillSwitch }: HeaderProps) {
  const engineState = status?.engine_state ?? 'PAUSED';
  const brokerMode = (status?.broker_mode ?? 'paper').toLowerCase();

  const badge = (() => {
    if (!wsConnected) {
      return {
        label: 'DISCONNECTED',
        dotClass: 'bg-rose-500 animate-pulse',
        pillClass: 'border-rose-500/40 bg-rose-500/10 text-rose-400',
      };
    }
    if (engineState === 'RUNNING') {
      return {
        label: 'RUNNING',
        dotClass: 'bg-emerald-400 animate-pulse',
        pillClass: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-400',
      };
    }
    if (engineState === 'PAUSED') {
      return {
        label: 'PAUSED',
        dotClass: 'bg-amber-400',
        pillClass: 'border-amber-500/40 bg-amber-500/10 text-amber-300',
      };
    }
    return {
      label: 'KILLED',
      dotClass: 'bg-rose-500',
      pillClass: 'border-rose-500/50 bg-rose-500/15 text-rose-400',
    };
  })();

  const modeBadge = (() => {
    if (brokerMode === 'live') {
      return {
        label: 'LIVE',
        isLive: true,
        dotClass: 'bg-rose-500',
        pillClass:
          'border-rose-500/80 bg-rose-600/25 text-rose-300 ring-1 ring-rose-500/50 shadow-sm shadow-rose-950/80 animate-pulse',
        subtitle: 'Multi-Symbol LIVE Perpetual Engine',
      };
    }
    if (brokerMode === 'testnet') {
      return {
        label: 'TESTNET',
        isLive: false,
        dotClass: 'bg-amber-400',
        pillClass: 'border-amber-400/50 bg-amber-500/15 text-amber-300',
        subtitle: 'Multi-Symbol Testnet Perpetual Engine',
      };
    }
    return {
      label: 'PAPER',
      isLive: false,
      dotClass: 'bg-sky-400',
      pillClass: 'border-sky-500/50 bg-sky-500/15 text-sky-400',
      subtitle: 'Multi-Symbol Paper Trading Engine',
    };
  })();

  return (
    <header className="sticky top-0 z-40 border-b border-zinc-800/90 bg-zinc-950/95 backdrop-blur-md">
      <div className="mx-auto flex h-14 max-w-[1600px] items-center justify-between px-3 sm:px-5">
        {/* Left: Branding + Heartbeat + Environment Mode Badge */}
        <div className="flex items-center gap-2 sm:gap-3 min-w-0">
          <div className="flex items-center gap-2">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-emerald-500/30 bg-emerald-500/10 text-emerald-400">
              <Activity className="h-4 w-4" />
            </div>
            <div className="leading-tight">
              <div className="flex items-center gap-1.5">
                <span className="text-sm sm:text-base font-bold tracking-tight text-zinc-100">
                  CRYPTOBOT
                </span>
                <span className="hidden sm:inline-block rounded bg-zinc-800 px-1.5 py-0.5 text-[10px] font-mono font-semibold text-sky-400">
                  V4-EMA100 · {status?.timeframe?.toUpperCase() ?? '4H'}
                </span>
              </div>
              <p className="hidden md:block text-[11px] text-zinc-400">
                {modeBadge.subtitle}
              </p>
            </div>
          </div>

          {/* Engine Heartbeat Indicator */}
          <div
            className={`inline-flex items-center gap-1.5 sm:gap-2 rounded-full border px-2 sm:px-2.5 py-1 text-[11px] sm:text-xs font-semibold tracking-wide ${badge.pillClass}`}
          >
            {!wsConnected ? (
              <WifiOff className="h-3.5 w-3.5 shrink-0" />
            ) : (
              <span className={`h-2 w-2 shrink-0 rounded-full ${badge.dotClass}`} />
            )}
            <span>{badge.label}</span>
            {status?.heartbeat_ts ? (
              <span className="hidden sm:inline text-[11px] font-mono tabular-nums opacity-80">
                · {formatTimeOnly(status.heartbeat_ts)}
              </span>
            ) : null}
          </div>

          {/* Broker Environment Mode Indicator (PAPER Blue / TESTNET Yellow / LIVE Red Flashing) */}
          <div
            data-testid="broker-mode-badge"
            title={`Execution Environment: ${modeBadge.label}`}
            className={`inline-flex items-center gap-1.5 rounded-full border px-2 sm:px-2.5 py-1 text-[11px] sm:text-xs font-mono font-bold tracking-wider ${modeBadge.pillClass}`}
          >
            {modeBadge.isLive ? (
              <span className="relative flex h-2 w-2 shrink-0">
                <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-rose-400 opacity-90" />
                <span className="relative inline-flex h-2 w-2 rounded-full bg-rose-500" />
              </span>
            ) : (
              <span className={`h-2 w-2 shrink-0 rounded-full ${modeBadge.dotClass}`} />
            )}
            <span>{modeBadge.label}</span>
          </div>
        </div>

        {/* Center/Right Live Tickers (Desktop XL) + Prominent Kill Switch */}
        <div className="flex items-center gap-3">
          {status?.live_prices && (
            <div className="hidden xl:flex items-center gap-2 rounded-lg border border-zinc-800 bg-zinc-900/80 px-3 py-1.5 text-xs">
              {(status.symbols || []).map((sym) => {
                const px = status.live_prices[sym];
                return (
                  <div key={sym} className="flex items-center gap-1.5 px-1.5 border-r last:border-r-0 border-zinc-800">
                    <span className="font-medium text-zinc-400">{sym.split('/')[0]}</span>
                    <span className="font-mono font-semibold tabular-nums text-zinc-100">
                      ${formatPrice(px)}
                    </span>
                  </div>
                );
              })}
            </div>
          )}

          <button
            type="button"
            onClick={onOpenKillSwitch}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/60 bg-rose-600 px-3 py-1.5 sm:px-3.5 sm:py-2 text-xs sm:text-sm font-bold text-white shadow-md shadow-rose-950/60 hover:bg-rose-500 active:bg-rose-700 transition-colors"
          >
            <OctagonAlert className="h-4 w-4 shrink-0" />
            <span>KILL SWITCH</span>
          </button>
        </div>
      </div>
    </header>
  );
}
