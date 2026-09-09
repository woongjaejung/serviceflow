import { defineConfig, devices } from '@playwright/test'
export default defineConfig({
  testDir: './e2e-oidc',
  fullyParallel: false,
  retries: 0,
  timeout: 90000,
  reporter: 'list',
  use: { baseURL: 'http://127.0.0.1:5173', trace: 'off', screenshot: 'off', video: 'off' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: { command: 'npm run dev -- --host 127.0.0.1 --port 5173', url: 'http://127.0.0.1:5173', reuseExistingServer: !process.env.CI },
})
