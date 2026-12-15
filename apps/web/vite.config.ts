import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import path from 'node:path'
import { defineConfig, type Plugin } from 'vite'
import { liaTaskerDonorPlugin } from '@lia/tasker-task-surfaces/vite-plugin'
import { pdoHeaderOverflowRecoveryPlugin } from './dev-server/header-overflow-recovery.mjs'

function pdoSourceAlias(): Plugin {
  return {
    name: 'pdo-source-alias',
    enforce: 'pre',
    resolveId(source, importer) {
      if (!source.startsWith('@/')) return null
      return this.resolve(path.resolve(__dirname, 'src', source.slice(2)), importer, { skipSelf: true })
    },
  }
}

export default defineConfig({
  plugins: [
    liaTaskerDonorPlugin(),
    pdoSourceAlias(),
    pdoHeaderOverflowRecoveryPlugin(),
    react(),
    tailwindcss(),
  ],
  resolve: {
    dedupe: ['react', 'react-dom', '@tanstack/react-query'],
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
