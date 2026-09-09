import { expect, test } from '@playwright/test'

type Account = { subject: string; token: string; tenant_id: string; customer_id: string; customer_name: string; tenant_name: string }

const accounts: Account[] = [
  { subject: 'customer-a', token: 'token-a', tenant_id: 'tenant-a', customer_id: 'customer-a', customer_name: '고객 A', tenant_name: '테넌트 A' },
  { subject: 'customer-b', token: 'token-b', tenant_id: 'tenant-b', customer_id: 'customer-b', customer_name: '고객 B', tenant_name: '테넌트 B' },
]

const assets = {
  'token-a': [{ id: 'asset-a', name: '공기 청정기 A', purchased_at: '2026-01-01T00:00:00Z', version: 1 }],
  'token-b': [{ id: 'asset-b', name: '공기 청정기 B', purchased_at: '2026-01-01T00:00:00Z', version: 1 }],
}

test('replacement approval reserves stock only on confirmation and remains queued after refresh', async ({ page }) => {
  let proposalCalls = 0
  let confirmCalls = 0
  const confirmPayloads: unknown[] = []
  const statuses = ['QUEUED', 'SUCCEEDED']

  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const token = request.headers().authorization?.replace('Bearer ', '')
    if (url.pathname === '/api/auth/session') return route.fulfill({ json: { mode: 'synthetic', authenticated: false } })
    if (url.pathname === '/api/demo/accounts') return route.fulfill({ json: accounts })
    if (url.pathname === '/api/assets') return route.fulfill({ json: assets[token as keyof typeof assets] ?? [] })
    if (url.pathname === '/api/inventory') {
      expect(token).toBe('token-a')
      return route.fulfill({ json: [{ part: 'filter', available: confirmCalls ? 9 : 10, reserved: confirmCalls ? 1 : 0 }, { part: 'motor', available: 10, reserved: 0 }] })
    }
    if (url.pathname === '/api/replacements' && request.method() === 'GET') {
      expect(token).toBe('token-a')
      if (!confirmCalls) return route.fulfill({ json: [] })
      const status = statuses.shift() ?? 'SUCCEEDED'
      return route.fulfill({ json: [{ id: 'replacement-1', action_id: 'action-1', asset_id: 'asset-a', asset_name: '공기 청정기 A', part: 'filter', destination: 'demo-home', status, confirmed_at: '2026-09-07T00:00:00Z', external_id: status === 'SUCCEEDED' ? 'receipt-123' : null, attempts: 0, last_error: null }] })
    }
    if (url.pathname === '/api/replacements' && request.method() === 'POST') {
      proposalCalls += 1
      expect(token).toBe('token-a')
      expect(JSON.parse(request.postData() ?? '{}')).toMatchObject({ asset_id: 'asset-a', part: 'filter', destination: 'demo-home' })
      return route.fulfill({ status: 201, json: { id: 'action-1', kind: 'PART_REPLACEMENT', status: 'NEEDS_CONFIRMATION', payload: { asset_id: 'asset-a', part: 'filter', destination: 'demo-home' }, payload_hash: 'stable-hash', confirmation: { id: 'confirmation-1', expires_at: '2026-09-07T01:00:00Z', consumed_at: null }, result: null } })
    }
    if (url.pathname === '/api/actions/action-1/confirm') {
      confirmCalls += 1
      expect(token).toBe('token-a')
      confirmPayloads.push(JSON.parse(request.postData() ?? '{}'))
      if (confirmCalls === 1) return route.abort('connectionreset')
      return route.fulfill({ json: { id: 'action-1', kind: 'PART_REPLACEMENT', status: 'QUEUED', payload: { asset_id: 'asset-a', part: 'filter', destination: 'demo-home' }, payload_hash: 'stable-hash', confirmation: { id: 'confirmation-1', expires_at: '2026-09-07T01:00:00Z', consumed_at: '2026-09-07T00:00:00Z' }, result: { replacement_id: 'replacement-1', part: 'filter', destination: 'demo-home', status: 'QUEUED', external_id: null } } })
    }
    return route.fulfill({ status: 404, json: { detail: 'unexpected route' } })
  })

  await page.goto('/')
  await page.getByRole('combobox', { name: '교체용 합성 계정 선택' }).selectOption('0')
  await expect(page.getByLabel('교체 제품')).toBeEnabled()
  await page.getByRole('button', { name: '교체 제안 만들기' }).click()
  expect(proposalCalls).toBe(1)
  expect(confirmCalls).toBe(0)
  await expect(page.getByLabel('부품 재고 목록').getByText('예약 재고 0개').first()).toBeVisible()
  await page.getByRole('button', { name: 'English', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Confirm replacement', exact: true })).toBeEnabled()
  await expect(page.getByLabel('Replacement product', { exact: true })).toHaveValue('asset-a')
  expect(proposalCalls).toBe(1)
  expect(confirmCalls).toBe(0)
  await page.getByRole('button', { name: '한국어', exact: true }).click()

  await page.getByRole('button', { name: '교체 확정' }).click()
  expect(confirmCalls).toBe(1)
  await expect(page.getByText('처리 결과를 아직 확인하지 못했습니다. 같은 제안 또는 확인 요청을 다시 보내면 중복 없이 저장된 상태를 확인합니다.')).toBeVisible()
  await page.getByRole('button', { name: '교체 확정' }).click()
  expect(confirmPayloads).toEqual([
    { confirmation_id: 'confirmation-1', payload_hash: 'stable-hash' },
    { confirmation_id: 'confirmation-1', payload_hash: 'stable-hash' },
  ])
  expect(confirmCalls).toBe(2)
  await expect(page.getByText('접수 대기', { exact: true })).toBeVisible()
  await expect(page.getByText('완료된 교체가 아닙니다. 외부 접수 대기열에서 처리될 예정입니다.')).toBeVisible()
  await expect(page.getByText('예약 재고 1개')).toBeVisible()
  await page.getByRole('button', { name: '교체 상태 새로고침' }).click()
  await expect(page.getByText('모의 배송 접수 완료', { exact: true })).toBeVisible()
  await expect(page.getByText('접수 대기', { exact: true })).toHaveCount(0)
  await expect(page.getByText('외부 접수 번호: receipt-123')).toHaveCount(2)
})

test('replacement account switch ignores late account data and unknown status is not shown as failed', async ({ page }) => {
  let assetARequest: (() => Promise<void>) | null = null
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const token = request.headers().authorization?.replace('Bearer ', '')
    if (url.pathname === '/api/auth/session') return route.fulfill({ json: { mode: 'synthetic', authenticated: false } })
    if (url.pathname === '/api/demo/accounts') return route.fulfill({ json: accounts })
    if (url.pathname === '/api/assets' && token === 'token-a') {
      await new Promise<void>((resolve) => { assetARequest = resolve })
      return route.fulfill({ json: assets['token-a'] })
    }
    if (url.pathname === '/api/assets') return route.fulfill({ json: assets['token-b'] })
    if (url.pathname === '/api/inventory') return route.fulfill({ json: [{ part: 'filter', available: 10, reserved: 0 }, { part: 'motor', available: 10, reserved: 0 }] })
    if (url.pathname === '/api/replacements') return route.fulfill({ json: token === 'token-b' ? [{ id: 'replacement-b', action_id: 'action-b', asset_id: 'asset-b', asset_name: '공기 청정기 B', part: 'motor', destination: 'demo-office', status: 'UNKNOWN_EXTERNAL_RESULT', confirmed_at: '2026-09-07T00:00:00Z', external_id: null, attempts: 1, last_error: 'connection lost' }, { id: 'legacy', action_id: null, asset_id: 'asset-b', asset_name: '이전 교체 기록', part: 'legacy-belt', destination: null, status: 'SUCCEEDED', confirmed_at: null, external_id: null, attempts: null, last_error: null }] : [] })
    return route.fulfill({ status: 404, json: { detail: 'unexpected route' } })
  })

  await page.goto('/')
  const selector = page.getByRole('combobox', { name: '교체용 합성 계정 선택' })
  await expect.poll(() => assetARequest !== null).toBe(true)
  await selector.selectOption('1')
  await expect(page.getByLabel('교체 제품').getByRole('option', { name: '공기 청정기 B' })).toHaveCount(1)
  await assetARequest?.()
  await expect(page.getByLabel('교체 제품').getByRole('option', { name: '공기 청정기 A' })).toHaveCount(0)
  await expect(page.getByLabel('교체 상태 목록').getByText('접수 결과 확인 중')).toBeVisible()
  await expect(page.getByText('실패')).toHaveCount(0)
  await expect(page.getByText('이전 교체 기록 / legacy-belt / 배송 정보 없음')).toBeVisible()
})
