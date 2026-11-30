import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

// The browser only talks to Vite on 127.0.0.1:5173; Vite proxies to the backend.
// changeOrigin stays false so the browser's Origin header (http://127.0.0.1:5173)
// reaches the backend unchanged: the CSRF check requires Origin == APP_ORIGIN.
// AHOY_BACKEND_URL points Vite elsewhere (the E2E run uses 4318); normal dev stays on 4317.
const backend = process.env.AHOY_BACKEND_URL ?? 'http://127.0.0.1:4317'
const proxied = { target: backend, changeOrigin: false }

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': proxied,
      '/auth': proxied,
      '/webhooks': proxied,
    },
  },
  preview: { host: '127.0.0.1', port: 5173, strictPort: true },
  test: {
    environment: 'jsdom',
    include: ['tests/**/*.test.{ts,tsx}'],
  },
})
