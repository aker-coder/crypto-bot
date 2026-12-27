export type EngineState = 'RUNNING' | 'PAUSED' | 'KILLED';
export type BrokerMode = 'paper' | 'testnet' | 'live';

export interface EngineConfig {
  risk_per_trade: number;
  max_daily_loss_pct: number;
  max_concurrent_positions: number;
  ema_period: number;
  rsi_period: number;
  atr_period: number;
  adx_period: number;
  adx_threshold: number;
  atr_sl_multiplier: number;
  atr_trail_multiplier: number;
  taker_fee_rate: number;
  slippage_rate: number;
  max_position_usdt?: number;
}

export interface EngineStatus {
  engine_state: EngineState;
  broker_mode?: BrokerMode;
  exchange_id?: string;
  heartbeat_ts: number;
  heartbeat_iso: string;
  uptime_sec: number;
  symbols: string[];
  timeframe: string;
  balance: number;
  unrealized_pnl: number;
  total_equity: number;
  daily_pnl: number;
  daily_pnl_pct: number;
  daily_realized_pnl: number;
  circuit_breaker_active: boolean;
  kill_switch_active: boolean;
  open_positions_count: number;
  ws_clients: number;
  live_prices: Record<string, number>;
  config: EngineConfig;
}

export interface OpenPosition {
  id: string;
  db_trade_id: number | null;
  symbol: string;
  side: 'LONG' | 'SHORT';
  size: number;
  entry_price: number;
  mark_price: number;
  initial_stop_loss: number | null;
  current_sl: number | null;
  trailing_stop_mult: number | null;
  highest_high: number | null;
  lowest_low: number | null;
  unrealized_pnl: number;
  unrealized_pnl_pct: number;
  opened_at: number;
  reason: string;
}

export interface TradeRecord {
  id: number;
  symbol: string;
  side: 'LONG' | 'SHORT';
  entry_price: number;
  exit_price: number | null;
  size: number;
  sl: number | null;
  current_sl: number | null;
  take_profit: number | null;
  trailing_stop_mult: number | null;
  pnl: number;
  fee: number;
  entry_reason: string | null;
  exit_reason: string | null;
  opened_at: number;
  closed_at: number | null;
  status: 'OPEN' | 'CLOSED';
}

export interface EquitySnapshot {
  id: number;
  timestamp: number;
  time: number;
  total_equity: number;
  available_balance: number;
  unrealized_pnl: number;
}

export interface SystemLog {
  id: number;
  timestamp: number;
  level: string;
  event_type: string;
  symbol: string | null;
  message: string;
}

export interface CandlePoint {
  timestamp: number;
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  is_closed: boolean;
  ema_100: number | null;
  rsi_14: number | null;
  atr_14: number | null;
  adx_14: number | null;
}

export interface ChartMarkerItem {
  trade_id: number;
  timestamp: number;
  time: number;
  type: 'ENTRY' | 'EXIT';
  side: 'LONG' | 'SHORT';
  action: 'BUY' | 'SELL';
  price: number;
  size: number;
  pnl: number | null;
  reason: string;
}

export interface ChartPayload {
  symbol: string;
  timeframe: string;
  count: number;
  candles: CandlePoint[];
  markers: ChartMarkerItem[];
}

export interface WsSnapshotMessage {
  type: 'SNAPSHOT';
  data: {
    status: EngineStatus;
    positions: OpenPosition[];
    logs: SystemLog[];
  };
}

export interface WsTickMessage {
  type: 'TICK';
  data: {
    status: EngineStatus;
    positions: OpenPosition[];
  };
}

export interface WsLogMessage {
  type: 'LOG';
  data: SystemLog;
}

export interface WsTradeEventMessage {
  type: 'TRADE_OPEN' | 'TRADE_CLOSE' | 'KILL_SWITCH' | 'PONG';
  data?: unknown;
}

export type WsIncomingMessage =
  | WsSnapshotMessage
  | WsTickMessage
  | WsLogMessage
  | WsTradeEventMessage;
