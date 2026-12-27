import { AlertTriangle, OctagonAlert, X } from 'lucide-react';

interface KillSwitchModalProps {
  open: boolean;
  openPositionsCount: number;
  loading: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}

export function KillSwitchModal({
  open,
  openPositionsCount,
  loading,
  onCancel,
  onConfirm,
}: KillSwitchModalProps) {
  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm p-4">
      <div
        role="dialog"
        aria-modal="true"
        className="w-full max-w-md rounded-xl border border-rose-500/40 bg-zinc-900 p-6 shadow-2xl shadow-rose-950/50"
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg bg-rose-500/15 border border-rose-500/40 text-rose-400">
              <OctagonAlert className="h-6 w-6" />
            </div>
            <div>
              <h2 className="text-lg font-bold text-zinc-100">緊急一鍵全平 (Kill Switch)</h2>
              <p className="text-xs text-rose-400 font-medium">EMERGENCY ENGINE HALT &amp; FLATTEN</p>
            </div>
          </div>
          <button
            type="button"
            onClick={onCancel}
            disabled={loading}
            className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100 transition-colors"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="mt-4 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3.5 text-sm text-zinc-200 space-y-1.5">
          <div className="flex items-center gap-2 font-semibold text-amber-300">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>確認執行緊急熔斷與平倉？</span>
          </div>
          <p className="text-xs text-zinc-300 leading-relaxed">
            此操作將立即把交易引擎切換為 <span className="font-mono font-bold text-rose-400">KILLED</span> 狀態，阻斷所有新進場訊號，並以市價立即強制平倉目前持有的{' '}
            <span className="font-mono font-bold tabular-nums text-white">{openPositionsCount}</span> 筆部位。
          </p>
        </div>

        <div className="mt-6 flex items-center justify-end gap-3">
          <button
            type="button"
            onClick={onCancel}
            disabled={loading}
            className="rounded-lg border border-zinc-700 bg-zinc-800 px-4 py-2.5 text-sm font-medium text-zinc-200 hover:bg-zinc-700 transition-colors disabled:opacity-50"
          >
            取消返回
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={loading}
            className="inline-flex items-center gap-2 rounded-lg bg-rose-600 px-4 py-2.5 text-sm font-bold text-white shadow-lg shadow-rose-900/40 hover:bg-rose-500 active:bg-rose-700 transition-colors disabled:opacity-50"
          >
            <OctagonAlert className="h-4 w-4" />
            <span>{loading ? '正在強制平倉...' : '確認緊急全平'}</span>
          </button>
        </div>
      </div>
    </div>
  );
}
