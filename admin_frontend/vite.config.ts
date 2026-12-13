import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwind from '@tailwindcss/vite'
import path from 'node:path'

export default defineConfig(({ mode }) => {
    const env = loadEnv(mode, process.cwd(), '')

    return {
        plugins: [react(), tailwind()],
        resolve: { alias: { '@': path.resolve(__dirname, './src') } },
        server: {
            host: true,
            port: 5173,
            strictPort: true,
            proxy: {
                // Keeps the httpOnly session cookie same-origin in development.
                '/api': {
                    target: env.VITE_API_TARGET ?? 'http://localhost:8001',
                    changeOrigin: true,
                    rewrite: (p) => p.replace(/^\/api/, '')
                }
            }
        }
    }
})