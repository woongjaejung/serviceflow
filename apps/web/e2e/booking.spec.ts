import { expect, test } from '@playwright/test'

type DemoAccount = {
  subject: string
  token: string
}

type Booking = {
  id: string
  asset_id: string
  slot_id: string
  status: 'ACTIVE' | 'CANCELLED'
  version: number
  asset_name?: string
  starts_at?: string
}

function bookingCountByStatus(rows: Booking[]) {
  return rows.reduce(
    (acc, row) => {
      if (row.status === 'ACTIVE') acc.active += 1
      else acc.cancelled += 1
      return acc
    },
    { active: 0, cancelled: 0 },
  )
}

test('actual API: creates proposal, confirms, changes, then cancels for deterministic demo account', async ({ page }, testInfo) => {
  const apiBase = 'http://127.0.0.1:5173'

  const parseJson = async <T, >(response: Awaited<ReturnType<typeof page.request.get>>) => {
    const body = await response.json()
    return body as T
  }

  const getBookings = async (token: string) => {
    const response = await page.request.get(`${apiBase}/api/bookings`, {
      headers: { Authorization: `Bearer ${token}` },
    })
    expect(response.status(), 'GET /api/bookings should be reachable for the demo token').toBe(200)
    return parseJson<Booking[]>(response)
  }

  const readiness = await page.request.get(`${apiBase}/health/ready`)
  expect(readiness.status(), 'S1 API and database must be running for this test.').toBe(200)
  await expect(readiness.json()).resolves.toEqual({ status: 'ready', database: 'up' })

  const accountsResponse = await page.request.get(`${apiBase}/api/demo/accounts`)
  expect(accountsResponse.status(), 'demo account list endpoint must be ready').toBe(200)
  const accounts = await parseJson<DemoAccount[]>(accountsResponse)
  expect(accounts.length, '기본 데모 계정이 준비되어 있어야 합니다.').toBeGreaterThan(0)

  const selectedIndex = (18 + testInfo.workerIndex) % accounts.length
  const selectedAccount = accounts[selectedIndex]
  expect(selectedAccount.token, '선택한 데모 계정 토큰이 있어야 합니다.').toBeTruthy()

  await page.goto('/')
  await expect(page.getByRole('heading', { name: '서비스 예약' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '예약 확인 목록' })).toBeVisible()

  const accountSelect = page.getByRole('combobox', { name: '합성 계정 선택', exact: true })
  await expect(accountSelect).toBeVisible()
  const accountOptionCount = await accountSelect.locator('option').count()
  expect(accountOptionCount).toBeGreaterThan(selectedIndex)
  await accountSelect.selectOption({ index: selectedIndex })

  const createButton = page.getByRole('button', { name: '예약 확인' })
  const createProductSelect = page.getByLabel('예약 제안 제품')
  const createSlotSelect = page.getByLabel('예약 제안 방문 시간')
  await expect(createProductSelect).toBeEnabled({ timeout: 10000 })
  await expect(createSlotSelect).toBeEnabled({ timeout: 10000 })
  await expect(createButton).toBeEnabled({ timeout: 10000 })

  const preBookings = await getBookings(selectedAccount.token)
  const preCounts = bookingCountByStatus(preBookings)
  const bookingListItems = page.getByLabel('예약 목록').locator('li')
  await expect(bookingListItems).toHaveCount(preBookings.length)

  const assetSelectOptionCount = await createProductSelect.locator('option').count()
  const slotSelectOptionCount = await createSlotSelect.locator('option').count()
  expect(assetSelectOptionCount, '예약 제안 가능한 제품이 있어야 합니다.').toBeGreaterThan(0)
  expect(slotSelectOptionCount, '예약 제안 가능한 방문 시간이 있어야 합니다.').toBeGreaterThan(0)

  await createProductSelect.selectOption({ index: 0 })
  await createSlotSelect.selectOption({ index: 0 })
  await createButton.click()

  await expect(page.getByRole('heading', { name: '예약 확인', exact: true })).toBeVisible()

  const beforeConfirmBookings = await getBookings(selectedAccount.token)
  expect(beforeConfirmBookings.length).toBe(preBookings.length)

  await page.getByRole('button', { name: '예약 확정' }).click()
  await expect(page.getByText('요청이 확정되었고 예약 목록 및 방문 시간 목록을 갱신했습니다.')).toBeVisible()

  const expectedAfterCreateCount = preBookings.length + 1
  await expect(bookingListItems).toHaveCount(expectedAfterCreateCount)
  const postCreateBookings = await getBookings(selectedAccount.token)
  expect(postCreateBookings.length).toBe(expectedAfterCreateCount)

  await page.reload()
  await expect(accountSelect).toBeVisible()
  await accountSelect.selectOption({ index: selectedIndex })
  await expect(createButton).toBeEnabled({ timeout: 10000 })

  const postReloadBookings = await getBookings(selectedAccount.token)
  expect(postReloadBookings.length).toBe(expectedAfterCreateCount)

  const activeBookings = postReloadBookings.filter((booking) => booking.status === 'ACTIVE')
  expect(activeBookings.length, '활성 예약이 있어야 취소/변경 제어를 수행할 수 있습니다.').toBeGreaterThan(0)

  const activeBookingSelect = page.getByLabel('활성 예약 선택')
  await expect(activeBookingSelect).toBeEnabled({ timeout: 10000 })
  await expect(activeBookingSelect.locator('option')).toHaveCount(activeBookings.length, { timeout: 10000 })
  await activeBookingSelect.selectOption(activeBookings[0].id)

  const changeRadio = page.getByRole('radio', { name: '변경 제안' })
  await changeRadio.check()

  const managedSlotSelect = page.getByLabel('변경 방문 시간 선택')
  await expect(managedSlotSelect).toBeVisible({ timeout: 10000 })
  const managedSlotOptions = managedSlotSelect.locator('option')
  const managedSlotCount = await managedSlotOptions.count()
  expect(managedSlotCount).toBeGreaterThan(1)
  {
    const candidateValue = await managedSlotOptions.nth(1).getAttribute('value')
    expect(candidateValue).toBeTruthy()
    await managedSlotSelect.selectOption(candidateValue as string)
    await page.getByRole('button', { name: '변경 제안' }).click()
    await expect(page.getByRole('heading', { name: '예약 확인', exact: true })).toBeVisible()
    await page.route('**/api/slots', (route) => route.abort())
    await page.getByRole('button', { name: '예약 확정' }).click()
    await expect(page.getByText('예약은 확정되었지만 최신 목록을 불러오지 못했습니다. 데이터를 다시 불러와 주세요.')).toBeVisible()
    await page.unroute('**/api/slots')
    await page.getByRole('button', { name: '데이터 다시 불러오기' }).click()
    const changedBookings = await getBookings(selectedAccount.token)
    const changedBooking = changedBookings.find((booking) => booking.id === activeBookings[0].id)
    expect(changedBooking?.slot_id).toBe(candidateValue)
    expect(changedBooking?.version).toBe(activeBookings[0].version + 1)
  }

  const cancelRadio = page.getByRole('radio', { name: '취소 제안' })
  await cancelRadio.check()
  await page.getByRole('button', { name: '취소 제안' }).click()
  await expect(page.getByRole('heading', { name: '예약 확인', exact: true })).toBeVisible()
  await page.getByRole('button', { name: '예약 확정' }).click()
  await expect(page.getByText('요청이 확정되었고 예약 목록 및 방문 시간 목록을 갱신했습니다.')).toBeVisible()

  const finalBookings = await getBookings(selectedAccount.token)
  expect(finalBookings.length).toBe(postCreateBookings.length)
  const finalCounts = bookingCountByStatus(finalBookings)
  expect(finalCounts.active, '취소 후 활성 예약 수는 테스트 시작 이전과 일치해야 합니다.').toBe(preCounts.active)

})
