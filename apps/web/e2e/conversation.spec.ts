import { expect, test, type Page } from '@playwright/test'

type Action = {
  id: string; kind: string; status: string
  payload: { asset_id: string; slot_id: string; slot_starts_at: string }
  payload_hash: string; confirmation: { id: string; expires_at: string }
  result: { status: string; booking_id: string } | null
}
type Turn = { id: string; user_text: string; assistant_text: string; status: string; action_id: string | null; action: Action | null }
type View = { id: string; version: number; status: string; turns: Turn[]; pending_action: Action | null }

async function mockApi(page: Page) {
  const accounts = ['A', 'B'].map((id) => ({
    subject: id, token: `token-${id}`, customer_id: id, tenant_id: 'demo',
    tenant_name: '합성 조직', customer_name: `고객 ${id}`,
  }))
  const views: Record<string, View[]> = { A: [], B: [{ id: 'b-1', version: 1, status: 'ACTIVE', pending_action: null, turns: [
    { id: 'b-turn', user_text: 'B 전용 문의', assistant_text: 'B 전용 답변', status: 'COMPLETED', action: null, action_id: null },
  ] }] }
  const state = { dropNext: false, delayNext: false, release: () => {}, keys: [] as string[], modelCalls: 0, listReads: 0 }
  const seen = new Set<string>()
  await page.route('**/api/**', async (route) => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    if (path === '/api/auth/session') return route.fulfill({ json: { mode: 'synthetic', authenticated: false } })
    if (path === '/api/demo/accounts') return route.fulfill({ json: accounts })
    if (path.startsWith('/api/dev/')) return route.fulfill({ json: [] })
    const subject = req.headers()['authorization']?.replace('Bearer token-', '')
    if (!subject || !views[subject]) return route.fulfill({ status: 401, json: { detail: 'auth required' } })
    if (path === '/api/llm/status') return route.fulfill({ json: { mode: 'fake', model: 'gpt-5.6-luna', reasoning: 'none', calls: state.modelCalls, max_calls: 20, remaining_usd: 1, budget_usd: 1, charged_or_reserved_usd: 0 } })
    if (path === '/api/assets') return route.fulfill({ json: [{ id: 'asset-demo', name: '합성 공기청정기' }] })
    if (path === '/api/bookings' || path === '/api/slots') return route.fulfill({ json: [] })
    if (path === '/api/conversations') {
      if (req.method() === 'POST') {
        const view = { id: `${subject}-${views[subject].length + 1}`, version: 0, status: 'ACTIVE', turns: [], pending_action: null }
        views[subject].push(view)
        return route.fulfill({ status: 201, json: view })
      }
      state.listReads++
      return route.fulfill({ json: views[subject].map((v) => ({ id: v.id, status: v.status, version: v.version, created_at: '2026-09-07T00:00:00Z' })) })
    }
    const view = views[subject].find((v) => path.includes(`/conversations/${v.id}`))
    if (view && req.method() === 'GET') return route.fulfill({ json: view })
    if (view && path.endsWith('/handoff')) {
      view.status = 'NEEDS_HUMAN'
      view.pending_action = null
      return route.fulfill({ json: view })
    }
    if (view && path.endsWith('/messages')) {
      const body = req.postDataJSON() as { message: string; idempotency_key: string }
      state.keys.push(body.idempotency_key)
      if (!seen.has(body.idempotency_key)) {
        seen.add(body.idempotency_key)
        state.modelCalls++
        view.version++
        const action: Action | null = body.message.includes('빠른') ? {
          id: `action-${view.version}`, kind: 'BOOKING_CREATE', status: 'NEEDS_CONFIRMATION',
          payload: { asset_id: 'asset-demo', slot_id: 'slot-demo', slot_starts_at: '2026-09-08T00:00:00Z' },
          payload_hash: 'hash', confirmation: { id: 'confirmation', expires_at: '2099-01-01T00:00:00Z' }, result: null,
        } : null
        view.pending_action = action
        view.turns.push({ id: `turn-${view.version}`, user_text: body.message, assistant_text: action ? '예약 제안을 확인해 주세요.' : '원하는 방문 시간을 알려 주세요.', status: 'COMPLETED', action_id: action?.id ?? null, action })
      }
      if (state.dropNext) { state.dropNext = false; return route.abort('failed') }
      if (state.delayNext) { state.delayNext = false; await new Promise<void>((resolve) => { state.release = resolve }) }
      return route.fulfill({ json: view })
    }
    if (path.startsWith('/api/actions/') && path.endsWith('/confirm')) {
      for (const v of views[subject]) {
        const action = v.pending_action
        if (action && path.includes(action.id)) {
          action.status = 'SUCCEEDED'
          action.result = { status: 'ACTIVE', booking_id: 'booking-1' }
          v.pending_action = null
          return route.fulfill({ json: action })
        }
      }
    }
    return route.fulfill({ status: 404, json: { detail: 'not found' } })
  })
  return state
}

async function start(page: Page) {
  await page.goto('/')
  await expect(page.getByRole('button', { name: '새 대화', exact: true })).toBeEnabled()
  await page.getByRole('button', { name: '새 대화', exact: true }).click()
  await expect(page.getByLabel('상담 메시지')).toBeEnabled()
}

async function send(page: Page, text: string) {
  await page.getByLabel('상담 메시지').fill(text)
  await page.getByRole('button', { name: '보내기', exact: true }).click()
}

test('mock: authenticated budget, missing info, concrete confirmation, persisted result and handoff', async ({ page }) => {
  const state = await mockApi(page)
  await start(page)
  await expect(page.getByText(/모의 응답 모드/)).not.toBeVisible()
  await page.getByText('실습 환경 정보', { exact: true }).click()
  await expect(page.getByText(/모의 응답 모드/)).toBeVisible()
  expect(state.listReads).toBeLessThan(5)
  await send(page, '내 제품 예약해 줘')
  await expect(page.getByText('원하는 방문 시간을 알려 주세요.', { exact: false })).toBeVisible()
  await send(page, '가장 빠른 시간')
  const confirm = page.getByRole('button', { name: '대화 예약 확정', exact: true })
  await expect(confirm).toBeEnabled()
  await expect(page.getByText('제품: 합성 공기청정기')).toBeVisible()
  await expect(page.getByText(/방문 시간:.*2026/)).toBeVisible()
  await page.getByLabel('상담 메시지').fill('변경할게요')
  await expect(confirm).toBeDisabled()
  await send(page, '가장 빠른 시간으로 부탁해요')
  await confirm.click()
  await expect(page.getByRole('heading', { name: '예약이 저장되었습니다', exact: true })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('heading', { name: '예약이 저장되었습니다', exact: true })).toBeVisible()
  await page.getByRole('button', { name: '상담원에게 인계', exact: true }).click()
  await expect(page.getByLabel('상담 메시지')).toBeDisabled()
  await page.getByLabel('대화 계정 선택').selectOption('1')
  await expect(page.getByText('B 전용 답변', { exact: false })).toBeVisible()
  await expect(page.getByRole('heading', { name: '예약이 저장되었습니다', exact: true })).not.toBeVisible()
})

test('mock: response loss reuses the key and late account response cannot overwrite current transcript', async ({ page }) => {
  const state = await mockApi(page)
  await start(page)
  state.dropNext = true
  await send(page, '예약 문의')
  await expect(page.getByText(/처리 결과를 확인하지 못했습니다/)).toBeVisible()
  await page.getByRole('button', { name: '보내기', exact: true }).click()
  await expect(page.getByLabel('상담 메시지')).toHaveValue('')
  expect(state.keys).toHaveLength(2)
  expect(state.keys[0]).toBe(state.keys[1])
  expect(state.modelCalls).toBe(1)
  state.delayNext = true
  await send(page, 'A에서 늦게 도착할 요청')
  await expect.poll(() => state.keys.length).toBe(3)
  await page.getByLabel('대화 계정 선택').selectOption('1')
  await expect(page.getByText('B 전용 답변', { exact: false })).toBeVisible()
  state.release()
  await expect(page.getByText('A에서 늦게 도착할 요청', { exact: false })).not.toBeVisible()
  await expect(page.getByLabel('상담 메시지')).toBeEnabled()
})

test('mock: handoff during a pending model response leaves the conversation paused', async ({ page }) => {
  const state = await mockApi(page)
  await start(page)
  state.delayNext = true
  await send(page, '가장 빠른 시간')
  await expect.poll(() => state.keys.length).toBe(1)
  await page.getByRole('button', { name: '상담원에게 인계', exact: true }).click()
  await expect(page.getByText(/인계 요청을 저장하고 AI 상담을/)).toBeVisible()
  state.release()
  await expect(page.getByLabel('상담 메시지')).toBeDisabled()
  await expect(page.getByRole('button', { name: '대화 예약 확정', exact: true })).not.toBeVisible()
})

test.describe('display language', () => {
  test.use({ storageState: { cookies: [], origins: [] }, locale: 'ko-KR' })

  test('English default, Korean preference survives reload, mobile layout fits', async ({ page }) => {
    await page.route('**/api/auth/session', route => route.fulfill({ json: { mode: 'oidc', authenticated: false } }))
    await page.goto('/')
    await expect(page.locator('html')).toHaveAttribute('lang', 'en')
    await expect(page.getByRole('heading', { name: 'Welcome back.' })).toBeVisible()
    await page.getByRole('button', { name: '한국어', exact: true }).click()
    await expect(page.getByRole('link', { name: '로그인', exact: true })).toBeVisible()
    await page.reload()
    await expect(page.locator('html')).toHaveAttribute('lang', 'ko')
    await expect(page.getByRole('heading', { name: '다시 만나 반가워요.' })).toBeVisible()
    await page.setViewportSize({ width: 390, height: 844 })
    await page.getByRole('button', { name: 'English', exact: true }).click()
    await expect(page.getByRole('link', { name: 'Sign in', exact: true })).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  })

  test('switching preserves confirmation, draft, transcript and request counts', async ({ page }) => {
    const state = await mockApi(page)
    await page.goto('/')
    await page.getByRole('button', { name: '한국어', exact: true }).click()
    await start(page)
    await send(page, '가장 빠른 시간')
    const confirmKo = page.getByRole('button', { name: '대화 예약 확정', exact: true })
    await expect(confirmKo).toBeEnabled()
    const calls = state.modelCalls
    const reads = state.listReads
    await page.getByRole('button', { name: 'English', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Confirm booking in conversation', exact: true })).toBeEnabled()
    await expect(page.locator('.assistant-bubble')).toHaveText('ServiceFlow예약 제안을 확인해 주세요.')
    await page.getByLabel('Support message', { exact: true }).fill('Keep my draft — 작성 중')
    await page.getByRole('button', { name: '한국어', exact: true }).click()
    await expect(page.getByLabel('상담 메시지', { exact: true })).toHaveValue('Keep my draft — 작성 중')
    await expect(confirmKo).toBeDisabled()
    expect(state.modelCalls).toBe(calls)
    expect(state.listReads).toBe(reads)
  })

  test('language switch works when browser storage is unavailable', async ({ page }) => {
    await page.addInitScript(() => {
      Storage.prototype.getItem = () => { throw new DOMException('Storage disabled', 'SecurityError') }
      Storage.prototype.setItem = () => { throw new DOMException('Storage disabled', 'SecurityError') }
    })
    await page.route('**/api/auth/session', route => route.fulfill({ json: { mode: 'oidc', authenticated: false } }))
    await page.goto('/')
    await expect(page.getByRole('heading', { name: 'Welcome back.' })).toBeVisible()
    await page.getByRole('button', { name: '한국어', exact: true }).click()
    await expect(page.locator('html')).toHaveAttribute('lang', 'ko')
    await expect(page.getByRole('link', { name: '로그인', exact: true })).toBeVisible()
  })
})
