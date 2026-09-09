import { expect, test } from '@playwright/test'

test('actual fake conversation and shipping worker: confirm, accepted receipt, persisted state', async ({ page }) => {
  const accounts = await (await page.request.get('/api/demo/accounts')).json()
  let selected = -1
  for (let i = 0; i < accounts.length; i++) {
    const rows = await (await page.request.get('/api/replacements', { headers: { Authorization: `Bearer ${accounts[i].token}` } })).json()
    if (rows.length === 0) { selected = i; break }
  }
  expect(selected).toBeGreaterThanOrEqual(0)
  const headers = { Authorization: `Bearer ${accounts[selected].token}` }
  const mode = await (await page.request.get('/api/llm/status', { headers })).json()
  expect(mode.mode, 'Automated browser messages must use fake mode').toBe('fake')
  await page.goto('/')
  await page.getByLabel('대화 계정 선택').selectOption(String(selected))
  await page.getByRole('button', { name: '새 대화', exact: true }).click()
  const inventory = await (await page.request.get('/api/inventory', { headers })).json()
  await page.getByLabel('상담 메시지').fill('내 필터 부품을 집으로 교체 접수해 줘')
  await page.getByRole('button', { name: '보내기', exact: true }).click()
  const confirm = page.getByRole('button', { name: '대화 교체 확정', exact: true })
  await expect(confirm).toBeEnabled()
  await expect(page.getByText('데모 배송지: 데모 자택')).toBeVisible()
  expect(await (await page.request.get('/api/inventory', { headers })).json()).toEqual(inventory)
  const acceptedResponse = page.waitForResponse((r) => r.url().endsWith('/confirm') && r.request().method() === 'POST')
  await confirm.click()
  const queued = await (await acceptedResponse).json()
  expect(queued.status).toBe('QUEUED')
  await expect.poll(async () => (await (await page.request.get(`/api/actions/${queued.id}`, { headers })).json()).status, { timeout: 15000 }).toBe('SUCCEEDED')
  await page.getByRole('button', { name: '새로고침', exact: true }).click()
  await expect(page.getByText('가짜 배송 접수 완료', { exact: true })).toBeVisible()
  await page.getByText('실습 환경 정보', { exact: true }).click()
  await expect(page.getByText(/외부 접수 식별자 sim-/)).toBeVisible()
  await page.reload()
  await expect(page.getByText('가짜 배송 접수 완료', { exact: true })).toBeVisible()
  const record = (await (await page.request.get('/api/replacements', { headers })).json())[0]
  expect(record.external_id).toMatch(/^sim-/)
  await page.getByLabel('교체용 합성 계정 선택').selectOption(String(selected))
  await expect(page.getByLabel('교체 상태 목록').getByText('모의 배송 접수 완료')).toBeVisible()
  await page.getByRole('heading', { name: '부품 교체', exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({ path: '../../evidence/s3-desktop.png', fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.screenshot({ path: '../../evidence/s3-mobile.png', fullPage: true })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})
