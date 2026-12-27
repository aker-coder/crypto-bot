import { useEffect, useState } from 'react';
import { OctagonAlert, Pause, Play, Save, Sliders } from 'lucide-react';
import type { EngineConfig, EngineStatus } from '../types/trading';

interface StrategyControlsProps {
  status: EngineStatus | null;
  busy: boolean;
  onToggleEngine: (target?: 'RUNNING' | 'PAUSED') => Promise<void>;
  onSaveConfig: (patch: Partial<EngineConfig>) => Promise<void>;
  onOpenKillSwitch: () => void;
  showKillSwitchCard?: boolean;
}

const RISK_PRESETS = [0.01, 0.015, 0.02, 0.03];

export function StrategyControls({
  status,
  busy,
  onToggleEngine,
  onSaveConfig,
  onOpenKillSwitch,
  showKillSwitchCard = false,
}: StrategyControlsProps) {
  const engineState = status?.engine_state ?? 'PAUSED';
  const cfg = status?.config;

  const [riskPct, setRiskPct] = useState<string>('2.0');
  const [dailyLossPct, setDailyLossPct] = useState<string>('6.0');
  const [maxPositions, setMaxPositions] = useState<string>('3');
  const [adxThreshold, setAdxThreshold] = useState<string>('20');
  const [savedNotice, setSavedNotice] = useState(false);

  useEffect(() => {
    if (!cfg) return;
    setRiskPct((cfg.risk_per_trade * 100).toFixed(1));
    setDailyLossPct((cfg.max_daily_loss_pct * 100).toFixed(1));
    setMaxPositions(String(cfg.max_concurrent_positions));
    setAdxThreshold(String(cfg.adx_threshold));
  }, [
    cfg?.risk_per_trade,
    cfg?.max_daily_loss_pct,
    cfg?.max_concurrent_positions,
    cfg?.adx_threshold,
  ]);

  const handleApply = async (e: React.FormEvent) => {
    e.preventDefault();
    const r = Number(riskPct) / 100;
    const d = Number(dailyLossPct) / 100;
    const m = Number(maxPositions);
    const a = Number(adxThreshold);
    if (Number.isNaN(r) || r <= 0 || r > 0.2) return;

    await onSaveConfig({
      risk_per_trade: r,
      max_daily_loss_pct: d,
      max_concurrent_positions: m,
      adx_threshold: a,
    });
    setSavedNotice(true);
    window.setTimeout(() => setSavedNotice(false), 2000);
  };

  return (
    <div className="rounded-xl border border-zinc-800/90 bg-zinc-900/60 p-3.5 space-y-4">
      {/* Engine Master Toggle */}
      <div className="flex items-center justify-between gap-3">
        <div>
          <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-300">
            策略引擎控制 (Engine Control)
          </h3>
          <p className="text-[11px] text-zinc-400 mt-0.5">
            {engineState === 'RUNNING'
              ? '自動監控 4H 收盤訊號與 10s 移動止損'
              : engineState === 'PAUSED'
                ? '已暫停新開倉（既有持倉仍維持止損保護）'
                : '緊急熔斷已啟動（所有倉位已平倉）'}
          </p>
        </div>

        {engineState === 'RUNNING' ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => void onToggleEngine('PAUSED')}
            className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/15 px-3 py-2 text-xs font-bold text-amber-300 hover:bg-amber-500/25 transition-colors disabled:opacity-50 shrink-0"
          >
            <Pause className="h-3.5 w-3.5" />
            <span>暫停引擎</span>
          </button>
        ) : (
          <button
            type="button"
            disabled={busy}
            onClick={() => void onToggleEngine('RUNNING')}
            className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/50 bg-emerald-600 px-3 py-2 text-xs font-bold text-white hover:bg-emerald-500 transition-colors disabled:opacity-50 shrink-0"
          >
            <Play className="h-3.5 w-3.5" />
            <span>{engineState === 'KILLED' ? '解除熔斷並啟動' : '啟動引擎'}</span>
          </button>
        )}
      </div>

      {/* Dynamic Risk & Parameter Form */}
      <form onSubmit={(e) => void handleApply(e)} className="border-t border-zinc-800/80 pt-3 space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-1.5 text-xs font-semibold text-zinc-300">
            <Sliders className="h-3.5 w-3.5 text-sky-400" />
            <span>動態風控與策略參數</span>
          </div>
          {savedNotice && (
            <span className="text-[11px] font-medium text-emerald-400">已套用更新</span>
          )}
        </div>

        {/* Quick Risk Presets */}
        <div>
          <div className="flex items-center justify-between text-[11px] text-zinc-400 mb-1.5">
            <span>單筆風險比例 (Risk / Trade)</span>
            <span className="font-mono tabular-nums text-zinc-200">{riskPct}%</span>
          </div>
          <div className="grid grid-cols-4 gap-1.5 mb-2">
            {RISK_PRESETS.map((preset) => {
              const label = (preset * 100).toFixed(1);
              const active = Number(riskPct).toFixed(1) === label;
              return (
                <button
                  key={label}
                  type="button"
                  onClick={() => setRiskPct(label)}
                  className={`rounded-md py-1 text-xs font-mono tabular-nums font-semibold border transition-colors ${
                    active
                      ? 'border-sky-500/50 bg-sky-500/15 text-sky-300'
                      : 'border-zinc-800 bg-zinc-950 text-zinc-400 hover:bg-zinc-800'
                  }`}
                >
                  {label}%
                </button>
              );
            })}
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2.5 text-xs">
          <label className="block">
            <span className="text-[11px] text-zinc-400">單筆風險 (%)</span>
            <input
              type="number"
              step="0.1"
              min="0.1"
              max="20"
              value={riskPct}
              onChange={(e) => setRiskPct(e.target.value)}
              className="mt-1 w-full rounded-lg border border-zinc-800 bg-zinc-950 px-2.5 py-1.5 font-mono tabular-nums text-zinc-100 focus:border-sky-500 focus:outline-none"
            />
          </label>

          <label className="block">
            <span className="text-[11px] text-zinc-400">每日熔斷上限 (%)</span>
            <input
              type="number"
              step="0.5"
              min="1"
              max="50"
              value={dailyLossPct}
              onChange={(e) => setDailyLossPct(e.target.value)}
              className="mt-1 w-full rounded-lg border border-zinc-800 bg-zinc-950 px-2.5 py-1.5 font-mono tabular-nums text-zinc-100 focus:border-sky-500 focus:outline-none"
            />
          </label>

          <label className="block">
            <span className="text-[11px] text-zinc-400">最多同時持倉數</span>
            <input
              type="number"
              step="1"
              min="1"
              max="10"
              value={maxPositions}
              onChange={(e) => setMaxPositions(e.target.value)}
              className="mt-1 w-full rounded-lg border border-zinc-800 bg-zinc-950 px-2.5 py-1.5 font-mono tabular-nums text-zinc-100 focus:border-sky-500 focus:outline-none"
            />
          </label>

          <label className="block">
            <span className="text-[11px] text-zinc-400">ADX(14) 趨勢門檻</span>
            <input
              type="number"
              step="1"
              min="0"
              max="60"
              value={adxThreshold}
              onChange={(e) => setAdxThreshold(e.target.value)}
              className="mt-1 w-full rounded-lg border border-zinc-800 bg-zinc-950 px-2.5 py-1.5 font-mono tabular-nums text-zinc-100 focus:border-sky-500 focus:outline-none"
            />
          </label>
        </div>

        <button
          type="submit"
          disabled={busy}
          className="w-full inline-flex items-center justify-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/15 py-2 text-xs font-semibold text-sky-300 hover:bg-sky-500/25 transition-colors disabled:opacity-50"
        >
          <Save className="h-3.5 w-3.5" />
          <span>套用參數設定 (PATCH /api/config)</span>
        </button>
      </form>

      {showKillSwitchCard && (
        <div className="border-t border-zinc-800/80 pt-3">
          <button
            type="button"
            onClick={onOpenKillSwitch}
            className="w-full inline-flex items-center justify-center gap-2 rounded-lg border border-rose-500/50 bg-rose-600/90 py-2.5 text-xs font-bold text-white shadow-md shadow-rose-950/50 hover:bg-rose-500 transition-colors"
          >
            <OctagonAlert className="h-4 w-4" />
            <span>緊急暫停並一鍵市價全平 (KILL SWITCH)</span>
          </button>
        </div>
      )}
    </div>
  );
}
