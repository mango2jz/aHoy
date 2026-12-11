import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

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
