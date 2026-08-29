import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwind from '@tailwindcss/vite'
import path from 'node:path'

export default defineConfig({
    plugins: [react(), tailwind()],
    resolve: { alias: { '@': path.resolve(__dirname, './src') } },
    server: {
        port: 5173,
        proxy: {
            // Keeps the httpOnly session cookie same-origin in development.
            '/api': {
                target: 'http://localhost:8001',
                changeOrigin: true,
                rewrite: (p) => p.replace(/^\/api/, '')
            }
        }
    }
})
