import { resolve } from 'node:path'
import { defineConfig } from '@playwright/test'

const origin = 'http://127.0.0.1:18946'

export default defineConfig({
  testDir: '.',
  testMatch: 'project-folder-access.spec.ts',
  timeout: 60_000,
  expect: { timeout: 10_000 },
  use: { baseURL: origin },
  webServer: {
    command: 'pnpm --dir apps/web exec vite --host 127.0.0.1 --port 18946 --strictPort',
    cwd: resolve(__dirname, '../..'),
    env: { VITE_PDO_API_ORIGIN: '' },
    url: origin,
    reuseExistingServer: false,
  },
})
