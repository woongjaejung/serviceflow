import { expect, test } from '@playwright/test'

test('actual API: saves a developer record and shows it after reload', async ({ page }) => {
  const readiness = await page.request.get('/health/ready')
  expect(readiness.status(), 'The P0 API and database must be running for this test.').toBe(200)
  await expect(readiness.json()).resolves.toEqual({ status: 'ready', database: 'up' })

  const note = `저장 지속성 Playwright 확인 ${Date.now()}`
  await page.goto('/')
  await page.getByText('개발 연결 점검 (P0)', { exact: true }).click()
  await expect(page.getByRole('heading', { name: 'ServiceFlow' })).toBeVisible()
  await expect(page.getByText('준비됨')).toBeVisible()

  await page.locator('#note').fill(note)
  await page.getByRole('button', { name: '기록 저장' }).click()
  await expect(page.getByText(note)).toBeVisible()

  await page.reload()
  await page.getByText('개발 연결 점검 (P0)', { exact: true }).click()
  await expect(page.getByText(note)).toBeVisible()
})

test('mobile layout does not create horizontal scrolling', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  await page.getByText('개발 연결 점검 (P0)', { exact: true }).click()
  const hasNoHorizontalOverflow = await page.locator('body').evaluate((body) => body.scrollWidth <= window.innerWidth)
  expect(hasNoHorizontalOverflow).toBe(true)
})

for (const status of [200, 503]) {
test(`shows an explicit dependency warning for not_ready with HTTP ${status}`, async ({ page }) => {
  await page.route('**/health/live', async (route) => {
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify({ status: 'alive' }) })
  })
  await page.route('**/health/ready', async (route) => {
    await route.fulfill({
      status,
      contentType: 'application/json',
      body: JSON.stringify({ status: 'not_ready', database: 'unavailable' }),
    })
  })
  await page.route('**/api/dev/records', async (route) => {
    await route.fulfill({ contentType: 'application/json', body: '[]' })
  })

  await page.goto('/')
  await page.getByText('개발 연결 점검 (P0)', { exact: true }).click()
  await expect(page.getByText('DB 연결 확인 필요')).toBeVisible()
  await expect(page.getByText('기록 저장은 준비 상태가 된 뒤에 가능합니다.')).toBeVisible()
  await expect(page.getByRole('button', { name: '기록 저장' })).toBeDisabled()
})

}
