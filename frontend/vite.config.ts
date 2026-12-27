import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';
import { VitePWA } from 'vite-plugin-pwa';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', '');
  const apiTarget = (env.VITE_API_URL || 'http://127.0.0.1:8000').trim().replace(/\/+$/, '');
  const wsTarget = (
    env.VITE_WS_URL
      ? env.VITE_WS_URL.trim().replace(/\/ws\/live\/?$/i, '').replace(/\/+$/, '')
      : apiTarget.replace(/^https:\/\//i, 'wss://').replace(/^http:\/\//i, 'ws://')
  );

  return {
    plugins: [
      react(),
      VitePWA({
        registerType: 'autoUpdate',
        includeAssets: ['pwa-icon.svg'],
        manifest: {
          name: 'Crypto Automated Trading System',
          short_name: 'CryptoBot',
          description: 'V4-EMA100 4H Automated Crypto Paper & Live Trading Dashboard',
          theme_color: '#09090b',
          background_color: '#09090b',
          display: 'standalone',
          orientation: 'portrait-primary',
          start_url: '/',
          icons: [
            {
              src: '/pwa-icon.svg',
              sizes: '192x192 512x512',
              type: 'image/svg+xml',
              purpose: 'any maskable',
            },
          ],
        },
        workbox: {
          globPatterns: ['**/*.{js,css,html,svg,png,ico}'],
          navigateFallbackDenylist: [/^\/api\//, /^\/ws\//],
        },
      }),
    ],
    server: {
      port: 5173,
      proxy: {
        '/api': {
          target: apiTarget,
          changeOrigin: true,
          secure: true,
        },
        '/ws': {
          target: wsTarget,
          changeOrigin: true,
          ws: true,
          secure: true,
        },
      },
    },
  };
});
