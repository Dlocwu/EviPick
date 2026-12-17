import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({ mode }) => {
  // Server-only settings: never expose service credentials through VITE_* variables.
  const env = { ...loadEnv(mode, '..', 'EVIPICK_'), ...loadEnv(mode, '.', 'EVIPICK_'), ...process.env };
  const apiProxy = {
    target: env.EVIPICK_API_URL || 'http://127.0.0.1:8000',
    changeOrigin: true,
    rewrite: (path: string) => path.replace(/^\/api(?=\/|$)/, ''),
    headers: { ...(env.EVIPICK_API_KEY ? { 'X-EviPick-API-Key': env.EVIPICK_API_KEY } : {}),
      ...(env.EVIPICK_USER_TOKEN ? { 'X-EviPick-User-Token': env.EVIPICK_USER_TOKEN } : {}) },
  };
  return {
    plugins: [react()],
    server: { proxy: { '/api': apiProxy } },
    preview: { proxy: { '/api': apiProxy } },
  };
});
