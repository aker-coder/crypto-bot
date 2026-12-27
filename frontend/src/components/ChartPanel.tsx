import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ColorType,
  CrosshairMode,
  LineStyle,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from 'lightweight-charts';
import { RefreshCw } from 'lucide-react';
import { fetchCandles } from '../lib/api';
import { formatPrice } from '../lib/format';
import type { CandlePoint, ChartPayload } from '../types/trading';

const DEFAULT_SYMBOLS = ['BTC/USDT', 'ETH/USDT', 'SOL/USDT', 'BNB/USDT'];

interface ChartPanelProps {
  symbols?: string[];
  selectedSymbol: string;
  onSelectSymbol: (symbol: string) => void;
  livePrices?: Record<string, number>;
  tradeRefreshKey?: number;
  fullHeightMobile?: boolean;
}

export function ChartPanel({
  symbols = DEFAULT_SYMBOLS,
  selectedSymbol,
  onSelectSymbol,
  livePrices = {},
  tradeRefreshKey = 0,
  fullHeightMobile = false,
}: ChartPanelProps) {
  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const mainContainerRef = useRef<HTMLDivElement | null>(null);
  const rsiContainerRef = useRef<HTMLDivElement | null>(null);

  const mainChartRef = useRef<IChartApi | null>(null);
  const rsiChartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const emaSeriesRef = useRef<ISeriesApi<'Line'> | null>(null);
  const rsiSeriesRef = useRef<ISeriesApi<'Line'> | null>(null);
  const lastBarRef = useRef<CandlePoint | null>(null);
  const candleMapRef = useRef<Map<number, CandlePoint>>(new Map());
  const syncingRef = useRef(false);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [legendBar, setLegendBar] = useState<CandlePoint | null>(null);
  const [emaPeriodLabel, setEmaPeriodLabel] = useState(100);

  // Initialize main candlestick chart + synchronized RSI(14) sub-chart
  useEffect(() => {
    const mainEl = mainContainerRef.current;
    const rsiEl = rsiContainerRef.current;
    const wrapEl = wrapperRef.current;
    if (!mainEl || !rsiEl || !wrapEl) return;

    const initialWidth = Math.max(260, wrapEl.clientWidth);

    const commonLayout = {
      background: { type: ColorType.Solid, color: '#09090b' },
      textColor: '#a1a1aa',
      fontFamily: 'JetBrains Mono, ui-monospace, monospace',
      fontSize: 11,
    };

    const mainChart = createChart(mainEl, {
      width: initialWidth,
      height: mainEl.clientHeight || 360,
      layout: commonLayout,
      grid: {
        vertLines: { color: '#18181b' },
        horzLines: { color: '#18181b' },
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: '#52525b', width: 1, style: LineStyle.Dashed },
        horzLine: { color: '#52525b', width: 1, style: LineStyle.Dashed },
      },
      rightPriceScale: {
        borderColor: '#27272a',
        minimumWidth: 74,
        scaleMargins: { top: 0.08, bottom: 0.08 },
      },
      timeScale: {
        borderColor: '#27272a',
        timeVisible: true,
        secondsVisible: false,
        visible: false,
      },
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
    });

    const candleSeries = mainChart.addCandlestickSeries({
      upColor: '#10b981',
      downColor: '#f43f5e',
      borderUpColor: '#10b981',
      borderDownColor: '#f43f5e',
      wickUpColor: '#10b981',
      wickDownColor: '#f43f5e',
    });

    const emaSeries = mainChart.addLineSeries({
      color: '#38bdf8',
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: true,
      crosshairMarkerVisible: false,
    });

    const rsiChart = createChart(rsiEl, {
      width: initialWidth,
      height: rsiEl.clientHeight || 130,
      layout: commonLayout,
      grid: {
        vertLines: { color: '#18181b' },
        horzLines: { color: '#18181b' },
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: '#52525b', width: 1, style: LineStyle.Dashed },
        horzLine: { color: '#52525b', width: 1, style: LineStyle.Dashed },
      },
      rightPriceScale: {
        borderColor: '#27272a',
        minimumWidth: 74,
        scaleMargins: { top: 0.1, bottom: 0.1 },
      },
      timeScale: {
        borderColor: '#27272a',
        timeVisible: true,
        secondsVisible: false,
      },
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
    });

    const rsiSeries = rsiChart.addLineSeries({
      color: '#a78bfa',
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: true,
    });

    rsiSeries.createPriceLine({
      price: 60,
      color: '#f59e0b',
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      axisLabelVisible: true,
      title: '60',
    });

    rsiSeries.createPriceLine({
      price: 40,
      color: '#10b981',
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      axisLabelVisible: true,
      title: '40',
    });

    // Sync visible time range bi-directionally
    mainChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (syncingRef.current || !range) return;
      syncingRef.current = true;
      rsiChart.timeScale().setVisibleLogicalRange(range);
      syncingRef.current = false;
    });

    rsiChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (syncingRef.current || !range) return;
      syncingRef.current = true;
      mainChart.timeScale().setVisibleLogicalRange(range);
      syncingRef.current = false;
    });

    // Update top OHLC/Indicator legend on crosshair hover
    mainChart.subscribeCrosshairMove((param) => {
      if (!param.time) {
        if (lastBarRef.current) setLegendBar(lastBarRef.current);
        return;
      }
      const hovered = candleMapRef.current.get(Number(param.time));
      if (hovered) {
        setLegendBar(hovered);
      }
    });

    mainChartRef.current = mainChart;
    rsiChartRef.current = rsiChart;
    candleSeriesRef.current = candleSeries;
    emaSeriesRef.current = emaSeries;
    rsiSeriesRef.current = rsiSeries;

    const resizeObserver = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (!entry) return;
      const w = Math.floor(entry.contentRect.width);
      if (w > 0) {
        mainChart.applyOptions({ width: w, height: mainEl.clientHeight || 360 });
        rsiChart.applyOptions({ width: w, height: rsiEl.clientHeight || 130 });
      }
    });
    resizeObserver.observe(wrapEl);

    return () => {
      resizeObserver.disconnect();
      mainChart.remove();
      rsiChart.remove();
      mainChartRef.current = null;
      rsiChartRef.current = null;
      candleSeriesRef.current = null;
      emaSeriesRef.current = null;
      rsiSeriesRef.current = null;
    };
  }, []);

  const applyPayloadToCharts = useCallback((payload: ChartPayload) => {
    const candleSeries = candleSeriesRef.current;
    const emaSeries = emaSeriesRef.current;
    const rsiSeries = rsiSeriesRef.current;
    if (!candleSeries || !emaSeries || !rsiSeries) return;

    // Deduplicate & sort strictly ascending by unix seconds
    const byTime = new Map<number, CandlePoint>();
    for (const c of payload.candles) {
      byTime.set(c.time, c);
    }
    const sorted = Array.from(byTime.values()).sort((a, b) => a.time - b.time);
    candleMapRef.current = new Map(sorted.map((c) => [c.time, c]));

    candleSeries.setData(
      sorted.map((c) => ({
        time: c.time as UTCTimestamp,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      }))
    );

    emaSeries.setData(
      sorted
        .filter((c) => c.ema_100 !== null)
        .map((c) => ({
          time: c.time as UTCTimestamp,
          value: c.ema_100 as number,
        }))
    );

    rsiSeries.setData(
      sorted
        .filter((c) => c.rsi_14 !== null)
        .map((c) => ({
          time: c.time as UTCTimestamp,
          value: c.rsi_14 as number,
        }))
    );

    // Build historical Buy/Sell/Exit markers sorted strictly ascending by time
    const markers: SeriesMarker<Time>[] = payload.markers
      .map((m): SeriesMarker<Time> => {
        if (m.type === 'ENTRY') {
          const isLong = m.side === 'LONG';
          return {
            time: m.time as UTCTimestamp,
            position: isLong ? 'belowBar' : 'aboveBar',
            color: isLong ? '#10b981' : '#f43f5e',
            shape: isLong ? 'arrowUp' : 'arrowDown',
            text: isLong ? 'BUY' : 'SELL',
          };
        }
        const pnlTag = m.pnl !== null ? `${m.pnl >= 0 ? '+' : ''}${m.pnl.toFixed(0)}` : 'EXIT';
        return {
          time: m.time as UTCTimestamp,
          position: m.side === 'LONG' ? 'aboveBar' : 'belowBar',
          color: m.pnl !== null && m.pnl >= 0 ? '#38bdf8' : '#fb923c',
          shape: 'circle',
          text: `EXIT (${pnlTag})`,
        };
      })
      .sort((a, b) => Number(a.time) - Number(b.time));

    candleSeries.setMarkers(markers);

    const latest = sorted[sorted.length - 1] ?? null;
    lastBarRef.current = latest;
    setLegendBar(latest);
    setEmaPeriodLabel(100);
  }, []);

  const loadChartData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const payload = await fetchCandles(selectedSymbol, 200);
      applyPayloadToCharts(payload);
    } catch (err) {
      setError(err instanceof Error ? err.message : '無法載入 K 線資料');
    } finally {
      setLoading(false);
    }
  }, [selectedSymbol, applyPayloadToCharts]);

  useEffect(() => {
    void loadChartData();
  }, [loadChartData, tradeRefreshKey]);

  // Live ticker update on the active forming candle
  const liveSelectedPrice = livePrices[selectedSymbol];
  useEffect(() => {
    if (!liveSelectedPrice || !lastBarRef.current || !candleSeriesRef.current) return;
    const prev = lastBarRef.current;
    const updated: CandlePoint = {
      ...prev,
      close: liveSelectedPrice,
      high: Math.max(prev.high, liveSelectedPrice),
      low: Math.min(prev.low, liveSelectedPrice),
    };
    lastBarRef.current = updated;
    candleMapRef.current.set(updated.time, updated);
    candleSeriesRef.current.update({
      time: updated.time as UTCTimestamp,
      open: updated.open,
      high: updated.high,
      low: updated.low,
      close: updated.close,
    });
    setLegendBar((curr) => (curr && curr.time === updated.time ? updated : curr));
  }, [liveSelectedPrice]);

  return (
    <div className="flex flex-col rounded-xl border border-zinc-800/90 bg-zinc-950 overflow-hidden min-w-0">
      {/* Top Toolbar: Symbol Switcher + Refresh */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-800/90 bg-zinc-900/60 px-3 py-2">
        <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar">
          {symbols.map((sym) => {
            const active = sym === selectedSymbol;
            const px = livePrices[sym];
            return (
              <button
                key={sym}
                type="button"
                onClick={() => onSelectSymbol(sym)}
                className={`flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-semibold transition-colors whitespace-nowrap ${
                  active
                    ? 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/40'
                    : 'bg-zinc-900 text-zinc-400 border border-zinc-800 hover:bg-zinc-800 hover:text-zinc-200'
                }`}
              >
                <span>{sym}</span>
                {px ? (
                  <span className="font-mono tabular-nums text-[11px] opacity-90">
                    ${formatPrice(px)}
                  </span>
                ) : null}
              </button>
            );
          })}
        </div>

        <div className="flex items-center gap-2">
          <span className="rounded bg-zinc-800 px-2 py-0.5 text-[11px] font-mono font-semibold text-zinc-300">
            4H K線
          </span>
          <button
            type="button"
            onClick={() => void loadChartData()}
            disabled={loading}
            title="重新整理 K 線"
            className="rounded-lg border border-zinc-800 bg-zinc-900 p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100 transition-colors disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      {/* Live OHLC + EMA100 + RSI14 + ADX14 Legend Strip */}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-zinc-900 bg-zinc-950 px-3 py-1.5 text-[11px] font-mono tabular-nums">
        {legendBar ? (
          <>
            <span className="text-zinc-400">
              O <strong className="text-zinc-100">{formatPrice(legendBar.open)}</strong>
            </span>
            <span className="text-zinc-400">
              H <strong className="text-emerald-400">{formatPrice(legendBar.high)}</strong>
            </span>
            <span className="text-zinc-400">
              L <strong className="text-rose-400">{formatPrice(legendBar.low)}</strong>
            </span>
            <span className="text-zinc-400">
              C <strong className="text-zinc-100">{formatPrice(legendBar.close)}</strong>
            </span>
            <span className="text-sky-400">
              EMA({emaPeriodLabel}){' '}
              <strong>{legendBar.ema_100 !== null ? formatPrice(legendBar.ema_100) : '—'}</strong>
            </span>
            <span className="text-violet-400">
              RSI(14){' '}
              <strong>{legendBar.rsi_14 !== null ? legendBar.rsi_14.toFixed(1) : '—'}</strong>
            </span>
            <span className="text-amber-400">
              ADX(14){' '}
              <strong>{legendBar.adx_14 !== null ? legendBar.adx_14.toFixed(1) : '—'}</strong>
            </span>
            {!legendBar.is_closed && (
              <span className="rounded bg-amber-500/15 px-1.5 py-0.2 text-[10px] text-amber-300">
                FORMING (不參與訊號判定)
              </span>
            )}
          </>
        ) : (
          <span className="text-zinc-500">{loading ? '載入 K 線與指標中...' : '尚無 K 線資料'}</span>
        )}
      </div>

      {error && (
        <div className="bg-rose-500/10 border-b border-rose-500/30 px-3 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}

      {/* Resizable Chart Canvas Wrapper */}
      <div ref={wrapperRef} className="w-full min-w-0">
        <div
          ref={mainContainerRef}
          className={`w-full ${fullHeightMobile ? 'h-[340px] sm:h-[400px]' : 'h-[300px] sm:h-[380px]'}`}
        />
        <div className="flex items-center justify-between border-y border-zinc-800/80 bg-zinc-900/40 px-3 py-1 text-[10px] font-mono text-zinc-400">
          <span className="text-violet-300 font-semibold">RSI (14) 動能副圖</span>
          <span className="tabular-nums">多頭回檔上穿 40 · 空頭反彈下穿 60</span>
        </div>
        <div ref={rsiContainerRef} className="w-full h-[120px] sm:h-[135px]" />
      </div>
    </div>
  );
}
