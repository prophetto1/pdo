import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import path from 'node:path'
import { defineConfig } from 'vite'
import { pdoHeaderOverflowRecoveryPlugin } from './dev-server/header-overflow-recovery.mjs'

export default defineConfig({
  plugins: [
    pdoHeaderOverflowRecoveryPlugin(),
    react(),
    tailwindcss(),
  ],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  worker: {
    format: 'es',
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
  server: {
    host: '127.0.0.1',
    port: 8800,
    strictPort: true,
  },
  preview: {
    host: '127.0.0.1',
    port: 8800,
    strictPort: true,
  },
})
