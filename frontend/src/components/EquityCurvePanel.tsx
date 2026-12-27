import { useEffect, useRef } from 'react';
import {
  ColorType,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from 'lightweight-charts';
import { TrendingUp } from 'lucide-react';
import { formatUsd } from '../lib/format';
import type { EquitySnapshot } from '../types/trading';

interface EquityCurvePanelProps {
  snapshots: EquitySnapshot[];
  currentEquity?: number;
}

export function EquityCurvePanel({ snapshots, currentEquity }: EquityCurvePanelProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<'Area'> | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = createChart(el, {
      width: Math.max(220, el.clientWidth),
      height: 150,
      layout: {
        background: { type: ColorType.Solid, color: 'transparent' },
        textColor: '#a1a1aa',
        fontFamily: 'JetBrains Mono, ui-monospace, monospace',
        fontSize: 10,
      },
      grid: {
        vertLines: { visible: false },
        horzLines: { color: '#18181b' },
      },
      rightPriceScale: {
        borderColor: '#27272a',
        scaleMargins: { top: 0.15, bottom: 0.1 },
      },
      timeScale: {
        borderColor: '#27272a',
        timeVisible: true,
        secondsVisible: false,
      },
      handleScroll: false,
      handleScale: false,
    });

    const area = chart.addAreaSeries({
      lineColor: '#10b981',
      topColor: 'rgba(16, 185, 129, 0.25)',
      bottomColor: 'rgba(16, 185, 129, 0.01)',
      lineWidth: 2,
      priceLineVisible: false,
    });

    chartRef.current = chart;
    seriesRef.current = area;

    const ro = new ResizeObserver((entries) => {
      const w = Math.floor(entries[0]?.contentRect.width ?? 0);
      if (w > 0) chart.applyOptions({ width: w });
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!seriesRef.current || snapshots.length === 0) return;
    const dedup = new Map<number, number>();
    for (const s of snapshots) {
      dedup.set(s.time, s.total_equity);
    }
    const data = Array.from(dedup.entries())
      .sort((a, b) => a[0] - b[0])
      .map(([t, v]) => ({ time: t as UTCTimestamp, value: v }));
    seriesRef.current.setData(data);
    chartRef.current?.timeScale().fitContent();
  }, [snapshots]);

  const latestEq = currentEquity ?? snapshots[snapshots.length - 1]?.total_equity ?? 10_000;

  return (
    <div className="rounded-xl border border-zinc-800/90 bg-zinc-900/60 p-3.5 min-w-0">
      <div className="flex items-center justify-between mb-2">
        <div className="flex items-center gap-2">
          <TrendingUp className="h-4 w-4 text-emerald-400" />
          <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-300">
            模擬盤資產曲線 (Equity Curve)
          </h3>
        </div>
        <span className="text-xs font-mono font-bold tabular-nums text-emerald-400">
          {formatUsd(latestEq)}
        </span>
      </div>
      <div ref={containerRef} className="w-full h-[150px]" />
    </div>
  );
}
