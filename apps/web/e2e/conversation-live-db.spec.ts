import { expect, test } from '@playwright/test'

// Real API + PostgreSQL; assert fake mode before sending any potentially paid message.
test('actual database with fake model: ask, propose, confirm, reload, cancel', async ({ page }) => {
  const accounts = await (await page.request.get('/api/demo/accounts')).json()
  const index = 6
  const headers = { Authorization: `Bearer ${accounts[index].token}` }
  const status = await (await page.request.get('/api/llm/status', { headers })).json()
  expect(status.mode, 'Run the API with SERVICEFLOW_LLM_MODE=fake for automated browser tests').toBe('fake')
  await page.goto('/')
  await page.getByLabel('대화 계정 선택').selectOption(String(index))
  await page.getByRole('button', { name: '새 대화', exact: true }).click()
  const send = async (message: string) => {
    await page.getByLabel('상담 메시지').fill(message)
    await page.getByRole('button', { name: '보내기', exact: true }).click()
    await expect(page.getByLabel('상담 메시지')).toHaveValue('')
  }
  await send('수리 예약 부탁해요')
  await expect(page.getByText(/원하시는 예약 시간을 선택/)).toBeVisible()
  await send('가장 빠른 시간으로 예약해 주세요')
  const confirm = page.getByRole('button', { name: '대화 예약 확정', exact: true })
  await expect(confirm).toBeEnabled()
  await expect(page.getByText(/방문 시간:.*한국 시간/)).toBeVisible()
  const before = await (await page.request.get('/api/bookings', { headers })).json()
  await page.screenshot({ path: '../../evidence/s2-desktop.png', fullPage: true })
  await confirm.click()
  await expect(page.getByRole('heading', { name: '예약이 저장되었습니다', exact: true })).toBeVisible()
  const after = await (await page.request.get('/api/bookings', { headers })).json()
  expect(after.length).toBe(before.length + 1)
  await page.reload()
  await expect(page.getByRole('heading', { name: '예약이 저장되었습니다', exact: true })).toBeVisible()
  await send('예약 취소해 주세요')
  await expect(confirm).toBeEnabled()
  await confirm.click()
  await expect(page.getByRole('heading', { name: '예약 취소가 완료되었습니다', exact: true })).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  await page.screenshot({ path: '../../evidence/s2-mobile.png', fullPage: true })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  const finished = await (await page.request.get('/api/bookings', { headers })).json()
  expect(finished.filter((row: { status: string }) => row.status === 'ACTIVE').length).toBe(before.filter((row: { status: string }) => row.status === 'ACTIVE').length)
})
