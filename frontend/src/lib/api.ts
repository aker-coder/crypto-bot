import type {
  ChartPayload,
  EngineConfig,
  EngineStatus,
  EquitySnapshot,
  OpenPosition,
  SystemLog,
  TradeRecord,
} from '../types/trading';

const API_BASE = (import.meta.env.VITE_API_URL || '')
  .trim()
  .replace(/\/+$/, '')
  .replace(/\/api$/i, '');

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers || {}),
    },
    ...init,
  });

  if (!res.ok) {
    const text = await res.text().catch(() => '');
    throw new Error(`API ${res.status}: ${text || res.statusText}`);
  }

  return (await res.json()) as T;
}

export async function fetchStatus(): Promise<EngineStatus> {
  return requestJson<EngineStatus>('/api/status');
}

export async function fetchPositions(): Promise<OpenPosition[]> {
  const data = await requestJson<{ count: number; positions: OpenPosition[] }>('/api/positions');
  return data.positions;
}

export async function fetchTrades(limit = 100): Promise<TradeRecord[]> {
  const data = await requestJson<{ count: number; trades: TradeRecord[] }>(`/api/trades?limit=${limit}`);
  return data.trades;
}

export async function fetchEquity(limit = 300): Promise<EquitySnapshot[]> {
  const data = await requestJson<{ count: number; snapshots: EquitySnapshot[] }>(`/api/equity?limit=${limit}`);
  return data.snapshots;
}

export async function fetchLogs(limit = 80): Promise<SystemLog[]> {
  const data = await requestJson<{ count: number; logs: SystemLog[] }>(`/api/logs?limit=${limit}`);
  return data.logs.slice().reverse();
}

export async function fetchCandles(symbol: string, limit = 200): Promise<ChartPayload> {
  const slug = symbol.replace('/', '-');
  return requestJson<ChartPayload>(`/api/candles/${encodeURIComponent(slug)}?limit=${limit}`);
}

export async function toggleEngine(state?: 'RUNNING' | 'PAUSED'): Promise<{
  engine_state: EngineStatus['engine_state'];
  status: EngineStatus;
}> {
  return requestJson('/api/engine/toggle', {
    method: 'POST',
    body: JSON.stringify(state ? { state } : {}),
  });
}

export async function activateKillSwitch(): Promise<{
  engine_state: EngineStatus['engine_state'];
  flattened_count: number;
  status: EngineStatus;
}> {
  return requestJson('/api/engine/kill-switch', {
    method: 'POST',
  });
}

export async function patchRuntimeConfig(patch: Partial<Pick<
  EngineConfig,
  | 'risk_per_trade'
  | 'max_daily_loss_pct'
  | 'max_concurrent_positions'
  | 'ema_period'
  | 'adx_threshold'
  | 'atr_sl_multiplier'
  | 'atr_trail_multiplier'
>>): Promise<{ updated: string[]; config: EngineConfig }> {
  return requestJson('/api/config', {
    method: 'PATCH',
    body: JSON.stringify(patch),
  });
}

export function resolveWebSocketUrl(): string {
  const explicit = (import.meta.env.VITE_WS_URL || '').trim();
  if (explicit) {
    const normalized = explicit
      .replace(/^https:\/\//i, 'wss://')
      .replace(/^http:\/\//i, 'ws://')
      .replace(/\/+$/, '');
    if (/^wss?:\/\/[^/]+$/i.test(normalized)) {
      return `${normalized}/ws/live`;
    }
    return normalized;
  }

  if (API_BASE) {
    const wsBase = API_BASE
      .replace(/^https:\/\//i, 'wss://')
      .replace(/^http:\/\//i, 'ws://');
    return `${wsBase}/ws/live`;
  }

  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}/ws/live`;
}
