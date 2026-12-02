import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
export default defineConfig({
  plugins: [react()],
  base: '/',
  server: {
    host: '127.0.0.1',
    port: 5174,
    strictPort: true,
    proxy: {
      '/api': { target: 'http://127.0.0.1:5001', ws: true },
      '/health': 'http://127.0.0.1:5001',
      '/ready': 'http://127.0.0.1:5001',
      '/docs': 'http://127.0.0.1:5001',
      '/openapi.json': 'http://127.0.0.1:5001',
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks: {
          charts: ['echarts/core', 'echarts/charts', 'echarts/components', 'echarts/renderers'],
        },
      },
    },
  },
})
