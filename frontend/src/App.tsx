import { useCallback, useEffect, useState } from 'react';
import { BarChart2, CandlestickChart, LayoutDashboard, Sliders } from 'lucide-react';
import { ChartPanel } from './components/ChartPanel';
import { EquityCurvePanel } from './components/EquityCurvePanel';
import { Header } from './components/Header';
import { KillSwitchModal } from './components/KillSwitchModal';
import { LogConsole } from './components/LogConsole';
import { MetricCards } from './components/MetricCards';
import { PositionsPanel } from './components/PositionsPanel';
import { StrategyControls } from './components/StrategyControls';
import { TradesHistory } from './components/TradesHistory';
import { useTradingWebSocket } from './hooks/useWebSocket';
import {
  activateKillSwitch,
  fetchEquity,
  fetchLogs,
  fetchPositions,
  fetchStatus,
  fetchTrades,
  patchRuntimeConfig,
  toggleEngine,
} from './lib/api';
import type {
  EngineConfig,
  EngineStatus,
  EquitySnapshot,
  OpenPosition,
  SystemLog,
  TradeRecord,
  WsIncomingMessage,
} from './types/trading';

type MobileTab = 'overview' | 'chart' | 'trades' | 'control';

export default function App() {
  const [status, setStatus] = useState<EngineStatus | null>(null);
  const [positions, setPositions] = useState<OpenPosition[]>([]);
  const [trades, setTrades] = useState<TradeRecord[]>([]);
  const [equity, setEquity] = useState<EquitySnapshot[]>([]);
  const [logs, setLogs] = useState<SystemLog[]>([]);

  const [selectedSymbol, setSelectedSymbol] = useState<string>('BTC/USDT');
  const [mobileTab, setMobileTab] = useState<MobileTab>('overview');
  const [killModalOpen, setKillModalOpen] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [tradeRefreshKey, setTradeRefreshKey] = useState(0);

  const refreshHistoryData = useCallback(async () => {
    try {
      const [tradesData, equityData] = await Promise.all([fetchTrades(100), fetchEquity(300)]);
      setTrades(tradesData);
      setEquity(equityData);
      setTradeRefreshKey((k) => k + 1);
    } catch {
      // ignore transient error; WebSocket will re-sync on reconnect
    }
  }, []);

  // Initial REST hydration
  useEffect(() => {
    let active = true;
    const hydrate = async () => {
      try {
        const [st, pos, tr, eq, lg] = await Promise.all([
          fetchStatus(),
          fetchPositions(),
          fetchTrades(100),
          fetchEquity(300),
          fetchLogs(80),
        ]);
        if (!active) return;
        setStatus(st);
        setPositions(pos);
        setTrades(tr);
        setEquity(eq);
        setLogs(lg);
      } catch {
        // Backend may still be starting; WebSocket reconnect loop will populate state
      }
    };
    void hydrate();
    return () => {
      active = false;
    };
  }, []);

  const handleWsMessage = useCallback(
    (msg: WsIncomingMessage) => {
      if (msg.type === 'SNAPSHOT') {
        setStatus(msg.data.status);
        setPositions(msg.data.positions);
        if (msg.data.logs?.length) {
          setLogs(msg.data.logs);
        }
        return;
      }

      if (msg.type === 'TICK') {
        setStatus(msg.data.status);
        setPositions(msg.data.positions);
        return;
      }

      if (msg.type === 'LOG') {
        setLogs((prev) => [...prev.slice(-149), msg.data]);
        return;
      }

      if (msg.type === 'TRADE_OPEN' || msg.type === 'TRADE_CLOSE' || msg.type === 'KILL_SWITCH') {
        void refreshHistoryData();
      }
    },
    [refreshHistoryData]
  );

  const { connected: wsConnected } = useTradingWebSocket({ onMessage: handleWsMessage });

  const handleToggleEngine = async (target?: 'RUNNING' | 'PAUSED') => {
    setActionBusy(true);
    try {
      const res = await toggleEngine(target);
      setStatus(res.status);
    } finally {
      setActionBusy(false);
    }
  };

  const handleSaveConfig = async (patch: Partial<EngineConfig>) => {
    setActionBusy(true);
    try {
      await patchRuntimeConfig(patch);
      const fresh = await fetchStatus();
      setStatus(fresh);
    } finally {
      setActionBusy(false);
    }
  };

  const handleConfirmKillSwitch = async () => {
    setActionBusy(true);
    try {
      const res = await activateKillSwitch();
      setStatus(res.status);
      setPositions([]);
      setKillModalOpen(false);
      await refreshHistoryData();
    } finally {
      setActionBusy(false);
    }
  };

  const handleJumpToSymbolChart = (symbol: string) => {
    setSelectedSymbol(symbol);
    setMobileTab('chart');
  };

  const symbolsList = status?.symbols?.length
    ? status.symbols
    : ['BTC/USDT', 'ETH/USDT', 'SOL/USDT', 'BNB/USDT'];

  return (
    <div className="min-h-screen bg-zinc-950 text-zinc-100 flex flex-col">
      <Header
        status={status}
        wsConnected={wsConnected}
        onOpenKillSwitch={() => setKillModalOpen(true)}
      />

      {/* ==================== DESKTOP MULTI-COLUMN DASHBOARD (lg+) ==================== */}
      <main className="hidden lg:block flex-1 mx-auto w-full max-w-[1600px] px-5 py-4 space-y-4">
        <MetricCards status={status} />

        <div className="grid grid-cols-12 gap-4 items-start">
          {/* Left / Main Area (8 cols): 4H K-line + EMA100 + Markers + RSI14 + Equity Curve */}
          <div className="col-span-8 space-y-4 min-w-0">
            <ChartPanel
              symbols={symbolsList}
              selectedSymbol={selectedSymbol}
              onSelectSymbol={setSelectedSymbol}
              livePrices={status?.live_prices}
              tradeRefreshKey={tradeRefreshKey}
            />
            <EquityCurvePanel snapshots={equity} currentEquity={status?.total_equity} />
          </div>

          {/* Right Sidebar (4 cols): Controls + Live Positions + Scrolling Log Console */}
          <div className="col-span-4 space-y-4 min-w-0">
            <StrategyControls
              status={status}
              busy={actionBusy}
              onToggleEngine={handleToggleEngine}
              onSaveConfig={handleSaveConfig}
              onOpenKillSwitch={() => setKillModalOpen(true)}
            />
            <PositionsPanel positions={positions} onSelectSymbol={setSelectedSymbol} />
            <LogConsole logs={logs} maxHeightClass="max-h-[250px]" />
          </div>
        </div>

        {/* Bottom Full-Width Trade History Table */}
        <TradesHistory trades={trades} />
      </main>

      {/* ==================== MOBILE RWD 4-TAB VIEWPORT (< lg) ==================== */}
      <main className="lg:hidden flex-1 px-3 pt-3 pb-24 space-y-3">
        {mobileTab === 'overview' && (
          <>
            <MetricCards status={status} />
            <EquityCurvePanel snapshots={equity} currentEquity={status?.total_equity} />
            <PositionsPanel positions={positions} onSelectSymbol={handleJumpToSymbolChart} />
            <LogConsole logs={logs} maxHeightClass="max-h-[200px]" />
          </>
        )}

        {mobileTab === 'chart' && (
          <ChartPanel
            symbols={symbolsList}
            selectedSymbol={selectedSymbol}
            onSelectSymbol={setSelectedSymbol}
            livePrices={status?.live_prices}
            tradeRefreshKey={tradeRefreshKey}
            fullHeightMobile
          />
        )}

        {mobileTab === 'trades' && (
          <>
            <PositionsPanel positions={positions} onSelectSymbol={handleJumpToSymbolChart} />
            <TradesHistory trades={trades} />
          </>
        )}

        {mobileTab === 'control' && (
          <>
            <StrategyControls
              status={status}
              busy={actionBusy}
              onToggleEngine={handleToggleEngine}
              onSaveConfig={handleSaveConfig}
              onOpenKillSwitch={() => setKillModalOpen(true)}
              showKillSwitchCard
            />
            <LogConsole logs={logs} maxHeightClass="max-h-[220px]" />
          </>
        )}
      </main>

      {/* Fixed Mobile Bottom Navigation Bar */}
      <nav className="lg:hidden fixed bottom-0 inset-x-0 z-40 border-t border-zinc-800/90 bg-zinc-950/95 backdrop-blur-md pb-safe">
        <div className="grid grid-cols-4 h-16">
          {[
            { id: 'overview' as const, label: '總覽', icon: LayoutDashboard },
            { id: 'chart' as const, label: '圖表', icon: CandlestickChart },
            {
              id: 'trades' as const,
              label: '倉位/紀錄',
              icon: BarChart2,
              badge: positions.length > 0 ? positions.length : undefined,
            },
            { id: 'control' as const, label: '控制', icon: Sliders },
          ].map((tab) => {
            const Icon = tab.icon;
            const active = mobileTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setMobileTab(tab.id)}
                className={`relative flex flex-col items-center justify-center gap-1 text-[11px] font-semibold transition-colors ${
                  active ? 'text-emerald-400' : 'text-zinc-400 hover:text-zinc-200'
                }`}
              >
                <div className="relative">
                  <Icon className="h-5 w-5" />
                  {tab.badge ? (
                    <span className="absolute -top-1.5 -right-2.5 flex h-4 min-w-[16px] items-center justify-center rounded-full bg-emerald-500 px-1 text-[10px] font-mono font-bold tabular-nums text-zinc-950">
                      {tab.badge}
                    </span>
                  ) : null}
                </div>
                <span>{tab.label}</span>
              </button>
            );
          })}
        </div>
      </nav>

      {/* Kill Switch Secondary Confirmation Modal */}
      <KillSwitchModal
        open={killModalOpen}
        openPositionsCount={positions.length}
        loading={actionBusy}
        onCancel={() => setKillModalOpen(false)}
        onConfirm={() => void handleConfirmKillSwitch()}
      />
    </div>
  );
}
