import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
    plugins: [react(), tailwindcss()],
    define: {
        // React reads this at runtime; without it the bundle throws
        // "process is not defined" on a plain WordPress page.
        'process.env.NODE_ENV': JSON.stringify('production'),
    },
    build: {
        lib: {
            entry: 'src/mount.tsx',
            name: 'ECEChatWidget',
            // IIFE, not ES: a <script type="module"> is blocked on any page
            // served over plain http and fails silently on older browsers.
            // One self-executing file drops into wp_enqueue_script unchanged.
            formats: ['iife'],
            fileName: () => 'ece-chat-widget.js',
        },
        // React and ReactDOM are bundled in, not externalised. WordPress ships
        // its own React for the block editor, but it is a different version and
        // not loaded on the front end.
        rollupOptions: { external: [] },
        cssCodeSplit: false,
        emptyOutDir: true,
        target: 'es2023'
    },
})