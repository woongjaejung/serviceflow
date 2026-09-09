import { defineConfig, devices } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  testMatch: '**/developer-foundation.spec.ts',
  grep: /actual API|mobile layout/,
  workers: 1,
  retries: 0,
  reporter: 'list',
  use: { baseURL: 'http://127.0.0.1:8180', trace: 'off', storageState: { cookies: [], origins: [{ origin: 'http://127.0.0.1:8180', localStorage: [{ name: 'serviceflow.locale', value: 'ko' }] }] } },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
