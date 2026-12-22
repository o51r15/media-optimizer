import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Dev: the UI hot-reloads on :5173 and proxies API calls to the backend on :7979.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    host: '127.0.0.1', port: 5173, strictPort: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:7979',
        changeOrigin: true,
        configure(proxy) {
          proxy.on('proxyReq', (outgoing, request) => {
            const { host, origin } = request.headers
            if (!host || !['127.0.0.1:5173', 'localhost:5173'].includes(host)) {
              outgoing.setHeader('host', 'invalid')
            } else if (origin) {
              outgoing.setHeader('origin', origin === `http://${host}` ? 'http://127.0.0.1:7979' : 'null')
            }
          })
        },
      },
    },
  },
})
