import { useEffect, useRef, useState } from 'react';
import { resolveWebSocketUrl } from '../lib/api';
import type { WsIncomingMessage } from '../types/trading';

interface UseTradingWebSocketOptions {
  onMessage: (msg: WsIncomingMessage) => void;
}

export function useTradingWebSocket({ onMessage }: UseTradingWebSocketOptions) {
  const [connected, setConnected] = useState(false);
  const onMessageRef = useRef(onMessage);
  onMessageRef.current = onMessage;

  useEffect(() => {
    let unmounted = false;
    let ws: WebSocket | null = null;
    let reconnectTimer: number | undefined;
    let pingTimer: number | undefined;
    let attempt = 0;

    const cleanupSocket = () => {
      if (pingTimer !== undefined) {
        window.clearInterval(pingTimer);
        pingTimer = undefined;
      }
      if (ws) {
        ws.onopen = null;
        ws.onclose = null;
        ws.onerror = null;
        ws.onmessage = null;
        try {
          ws.close();
        } catch {
          // ignore close errors
        }
        ws = null;
      }
    };

    const connect = () => {
      if (unmounted) return;
      cleanupSocket();

      try {
        ws = new WebSocket(resolveWebSocketUrl());
      } catch {
        scheduleReconnect();
        return;
      }

      ws.onopen = () => {
        if (unmounted) return;
        attempt = 0;
        setConnected(true);
        pingTimer = window.setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            ws.send('ping');
          }
        }, 20_000);
      };

      ws.onmessage = (event) => {
        if (unmounted) return;
        try {
          const parsed = JSON.parse(event.data) as WsIncomingMessage;
          onMessageRef.current(parsed);
        } catch {
          // ignore malformed messages
        }
      };

      ws.onerror = () => {
        if (ws) {
          try {
            ws.close();
          } catch {
            // ignore
          }
        }
      };

      ws.onclose = () => {
        if (unmounted) return;
        setConnected(false);
        scheduleReconnect();
      };
    };

    const scheduleReconnect = () => {
      if (unmounted) return;
      attempt += 1;
      const delayMs = Math.min(1000 * Math.pow(2, attempt - 1), 15_000);
      reconnectTimer = window.setTimeout(connect, delayMs);
    };

    connect();

    return () => {
      unmounted = true;
      if (reconnectTimer !== undefined) {
        window.clearTimeout(reconnectTimer);
      }
      cleanupSocket();
    };
  }, []);

  return { connected };
}
