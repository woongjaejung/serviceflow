import { apiFetch, type CustomerIdentity } from './session'
import { getLocale, localizeMessage, t, useLocale } from './i18n'
import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react'

type ApiDetail = { code?: string; message?: string } | string
type DemoAccount = {
  subject: string
  token: string
  tenant_id: string
  customer_id: string
  customer_name: string
  tenant_name: string
}
type Asset = { id: string; name: string; purchased_at: string; version: number }
type Slot = { id: string; starts_at: string; version: number }
type Booking = {
  id: string
  asset_id: string
  slot_id: string
  status: 'ACTIVE' | 'CANCELLED'
  version: number
  asset_name?: string
  starts_at?: string
}
type BookingActionKind = 'BOOKING_CREATE' | 'BOOKING_CHANGE' | 'BOOKING_CANCEL'
type BookingActionStatus = 'NEEDS_CONFIRMATION' | 'SUCCEEDED'
type BookingActionConfirmation = { id: string; expires_at: string; consumed_at: string | null }
type BookingActionPayload = { kind: BookingActionKind; asset_id: string; slot_id?: string | null; booking_id?: string | null; slot_starts_at?: string | null }
type BookingActionResult = { booking_id: string; asset_id: string; slot_id: string; status: string; version: number }
type BookingActionCard = {
  id: string
  kind: BookingActionKind
  status: BookingActionStatus
  payload: BookingActionPayload
  payload_hash: string
  policy_version?: string
  confirmation: BookingActionConfirmation | null
  result: BookingActionResult | null
}

type DetailErrorResponse = { detail: ApiDetail }
type ApiList<T> = T[]
type ApiResponseError = { detail: ApiDetail } | DetailErrorResponse | Record<string, unknown>

type RequestOptions = {
  isWrite?: boolean
  timeoutMs?: number
}

function pollText() { return t('처리 결과를 확인하지 못했습니다. 상태를 다시 조회해 주세요.', 'The request result could not be confirmed. Check the status again.') }
const NO_TOKEN_TEXT = '계정을 먼저 선택해 주세요.'
const ACCOUNT_SESSION_KEY = 's1_booking_selected_subject'

class RequestError extends Error {
  constructor(
    public code: 'network' | 'timeout' | 'http' | 'parse',
    public userMessage: string,
  ) {
    super(userMessage)
  }
}

function normalizeTime(value: string) {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat(getLocale() === 'ko' ? 'ko-KR' : 'en-US', {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: 'Asia/Seoul',
  }).format(date)
}

function parseDetail(detail: ApiDetail | undefined): string {
  if (detail === undefined) return t('요청 처리 중 오류가 발생했습니다.', 'An error occurred while processing the request.')
  if (typeof detail === 'string') return detail
  if (detail.code === 'booking_conflict') return t('이미 예약된 제품이거나 다른 예약이 있는 시간입니다. 기존 예약을 변경하거나 다른 시간을 선택해 주세요.', 'This product is already booked or the selected time has another booking. Change an existing booking or select a different time.')
  if (typeof detail.message === 'string' && detail.message.length > 0) return detail.message
  if (typeof detail.code === 'string' && detail.code.length > 0) return detail.code
  return t('요청 처리 중 오류가 발생했습니다.', 'An error occurred while processing the request.')
}

async function readErrorMessage(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as ApiResponseError
    if (
      typeof body === 'object'
      && body !== null
      && 'detail' in body
      && typeof (body as { detail?: ApiDetail }).detail !== 'undefined'
    ) {
      return parseDetail((body as { detail?: ApiDetail }).detail)
    }
    return `${response.status} ${response.statusText}`.trim()
  } catch {
    return `${response.status} ${response.statusText}`.trim()
  }
}

function withRequestError(isWrite: boolean | undefined, error: unknown): string {
  if (error instanceof RequestError) {
    if (isWrite && (error.code === 'network' || error.code === 'timeout' || error.code === 'parse')) {
      return pollText()
    }
    return error.userMessage
  }
  if (error instanceof TypeError) {
    return isWrite ? pollText() : t('요청을 보내지 못했습니다.', 'The request could not be sent.')
  }
  if (error instanceof Error) {
    return error.message
  }
  return isWrite ? pollText() : t('알 수 없는 오류가 발생했습니다.', 'An unknown error occurred.')
}

async function requestJson<T>(url: string, token: string | undefined, init?: RequestInit, options?: RequestOptions): Promise<T> {
  const headers = new Headers(init?.headers)
  if (token && token.length > 0) {
    headers.set('Authorization', `Bearer ${token}`)
  }
  if (init?.body) {
    headers.set('Content-Type', 'application/json')
  }

  const timeoutMs = options?.timeoutMs ?? 10000
  const signal = init?.signal ?? (typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function'
    ? AbortSignal.timeout(timeoutMs)
    : undefined)

  try {
    const response = await apiFetch(url, { ...init, headers, signal })
    if (!response.ok) {
      const message = await readErrorMessage(response)
      throw new RequestError('http', message)
    }
    try {
      return (await response.json()) as T
    } catch {
      throw new RequestError('parse', t('응답 형식을 읽지 못했습니다.', 'The response format could not be read.'))
    }
  } catch (error) {
    if (error instanceof RequestError) {
      throw error
    }

    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new RequestError('timeout', options?.isWrite
        ? pollText()
        : t('요청이 처리되지 않아 시간 초과했습니다. 잠시 후 다시 시도해 주세요.', 'The request timed out. Please try again shortly.'))
    }

    throw new RequestError(
      'network',
      options?.isWrite
        ? pollText()
        : t('요청을 보내지 못했습니다. 네트워크 연결을 확인해 주세요.', 'The request could not be sent. Check your network connection.'),
    )
  }
}

export default function BookingPanel({ identity }: { identity?: CustomerIdentity }) {
  useLocale()
  const [accounts, setAccounts] = useState<DemoAccount[]>([])
  const [accountsLoading, setAccountsLoading] = useState(false)
  const [selectedAccountIndex, setSelectedAccountIndex] = useState('')
  const selectedAccount = useMemo(() => accounts[Number(selectedAccountIndex)] ?? null, [accounts, selectedAccountIndex])
  const selectedSubject = selectedAccount?.subject ?? ''

  const [assets, setAssets] = useState<Asset[]>([])
  const [slots, setSlots] = useState<Slot[]>([])
  const [bookings, setBookings] = useState<Booking[]>([])
  const [assetId, setAssetId] = useState('')
  const [slotId, setSlotId] = useState('')
  const [managedBookingId, setManagedBookingId] = useState('')
  const [manageSlotId, setManageSlotId] = useState('')
  const [actionKind, setActionKind] = useState<BookingActionKind>('BOOKING_CHANGE')

  const [dataLoading, setDataLoading] = useState(false)
  const [proposing, setProposing] = useState(false)
  const [confirming, setConfirming] = useState(false)

  const [message, setMessage] = useState<string | null>(null)
  const [actionCard, setActionCard] = useState<BookingActionCard | null>(null)

  const token = selectedAccount?.token
  const tokenMissingMessage = selectedAccountIndex === '' ? NO_TOKEN_TEXT : null
  const requestEpoch = useRef(0)

  const clearDraftAction = useCallback(() => {
    setActionCard(null)
  }, [])

  const bumpRequestEpoch = useCallback(() => {
    requestEpoch.current += 1
    return requestEpoch.current
  }, [])

  const restoreSelectedAccount = useCallback((accountList: DemoAccount[]) => {
    if (typeof window === 'undefined') return 0
    const saved = window.sessionStorage.getItem(ACCOUNT_SESSION_KEY)
    if (!saved) return accountList.length > 0 ? 0 : -1
    const restored = accountList.findIndex((account) => account.subject === saved)
    return restored >= 0 ? restored : 0
  }, [])

  const fetchAccounts = useCallback(async () => {
    const epoch = bumpRequestEpoch()
    setAccountsLoading(true)
    setMessage(null)
    try {
      const result = identity ? [identity] : await requestJson<ApiList<DemoAccount>>('/api/demo/accounts', undefined, { method: 'GET' })
      if (epoch !== requestEpoch.current) return
      setAccounts(result)
      if (result.length > 0) {
        const nextIndex = restoreSelectedAccount(result)
        setSelectedAccountIndex(String(nextIndex))
        if (nextIndex >= 0) {
          window.sessionStorage.setItem(ACCOUNT_SESSION_KEY, result[nextIndex]?.subject ?? '')
        }
      }
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setMessage(t(`계정 목록을 불러오지 못했습니다: ${withRequestError(false, error)}`, `Could not load the account list: ${withRequestError(false, error)}`))
      setAccounts([])
      setSelectedAccountIndex('')
    } finally {
      if (epoch === requestEpoch.current) {
        setAccountsLoading(false)
      }
    }
  }, [bumpRequestEpoch, restoreSelectedAccount, identity])

  const fetchAssets = useCallback(async (epoch = requestEpoch.current, requestToken = token, requestSubject = selectedSubject) => {
    if (!requestToken || !requestSubject) return
    try {
      const result = await requestJson<ApiList<Asset>>('/api/assets', requestToken, { method: 'GET' }, { isWrite: false })
      if (epoch !== requestEpoch.current || requestToken !== token || requestSubject !== selectedSubject) return
      setAssets(result)
      setAssetId(result[0]?.id ?? '')
      setManageSlotId('')
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setMessage(t(`자산을 불러오지 못했습니다: ${withRequestError(false, error)}`, `Could not load products: ${withRequestError(false, error)}`))
      setAssets([])
      setAssetId('')
    }
  }, [token, selectedSubject])

  const fetchSlots = useCallback(async (epoch = requestEpoch.current, requestToken = token, requestSubject = selectedSubject) => {
    if (!requestToken || !requestSubject) return
    try {
      const result = await requestJson<ApiList<Slot>>('/api/slots', requestToken, { method: 'GET' }, { isWrite: false })
      if (epoch !== requestEpoch.current || requestToken !== token || requestSubject !== selectedSubject) return
      setSlots(result)
      setSlotId(result[0]?.id ?? '')
      return true
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setMessage(t(`방문 시간을 불러오지 못했습니다: ${withRequestError(false, error)}`, `Could not load visit times: ${withRequestError(false, error)}`))
      setSlots([])
      setSlotId('')
      return false
    }
  }, [token, selectedSubject])

  const fetchBookings = useCallback(async (epoch = requestEpoch.current, requestToken = token, requestSubject = selectedSubject) => {
    if (!requestToken || !requestSubject) {
      setBookings([])
      return
    }

    try {
      const result = await requestJson<ApiList<Booking>>('/api/bookings', requestToken, { method: 'GET' }, { isWrite: false })
      if (epoch !== requestEpoch.current || requestToken !== token || requestSubject !== selectedSubject) return
      setBookings(result)
      const activeBooking = result.find((item) => item.status === 'ACTIVE')
      setManagedBookingId(activeBooking?.id ?? '')
      setManageSlotId('')
      return true
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setMessage(t(`예약을 불러오지 못했습니다: ${withRequestError(false, error)}`, `Could not load bookings: ${withRequestError(false, error)}`))
      setBookings([])
      setManagedBookingId('')
      setManageSlotId('')
      return false
    }
  }, [token, selectedSubject])

  const reloadAll = useCallback(async () => {
    if (!token || !selectedSubject) {
      setMessage(tokenMissingMessage ? t(tokenMissingMessage, 'Please select an account first.') : null)
      return
    }

    const epoch = bumpRequestEpoch()
    setDataLoading(true)
    setMessage(null)
    clearDraftAction()
    try {
      await Promise.all([
        fetchAssets(epoch, token, selectedSubject),
        fetchSlots(epoch, token, selectedSubject),
        fetchBookings(epoch, token, selectedSubject),
      ])
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setMessage(t(`데이터를 불러오지 못했습니다: ${withRequestError(false, error)}`, `Could not load data: ${withRequestError(false, error)}`))
    } finally {
      if (epoch === requestEpoch.current) {
        setDataLoading(false)
      }
    }
  }, [clearDraftAction, bumpRequestEpoch, fetchAssets, fetchBookings, fetchSlots, selectedSubject, token, tokenMissingMessage])

  const handleAccountChange = useCallback((value: string) => {
    const nextIndex = value === '' ? '' : String(value)
    if (nextIndex === selectedAccountIndex) return
    const selectedIndex = nextIndex === '' ? -1 : Number(nextIndex)
    const selected = selectedIndex >= 0 ? accounts[selectedIndex] : undefined

    bumpRequestEpoch()
    setSelectedAccountIndex(nextIndex)
    setActionCard(null)
    setAssets([])
    setSlots([])
    setBookings([])
    setManagedBookingId('')
    setAssetId('')
    setSlotId('')
    setManageSlotId('')
    setActionKind('BOOKING_CHANGE')

    if (selected?.subject) {
      window.sessionStorage.setItem(ACCOUNT_SESSION_KEY, selected.subject)
    } else if (typeof window !== 'undefined') {
      window.sessionStorage.removeItem(ACCOUNT_SESSION_KEY)
    }

  }, [accounts, bumpRequestEpoch, selectedAccountIndex])

  const findBookingLabel = useCallback((id: string | undefined) => {
    if (!id) return null
    const booking = bookings.find((item) => item.id === id)
    if (!booking) return null
    return `${booking.asset_name ?? t('제품', 'Product')} · ${booking.starts_at ? normalizeTime(booking.starts_at) : t('방문 시간 확인 필요', 'Visit time needs review')} · ${booking.status === 'ACTIVE' ? t('예약됨', 'Booked') : t('취소됨', 'Cancelled')}`
  }, [bookings])

  const findAssetLabel = useCallback((booking: { asset_id: string; asset_name?: string } | Booking) => {
    return booking.asset_name || assets.find((asset) => asset.id === booking.asset_id)?.name || booking.asset_id
  }, [assets])

  const findSlotLabel = useCallback((id: string | undefined, fallbackStartsAt?: string) => {
    if (!id && !fallbackStartsAt) return t('선택 없음', 'No selection')
    const matchingSlot = slots.find((slot) => slot.id === id)
    if (matchingSlot?.starts_at) {
      return normalizeTime(matchingSlot.starts_at)
    }
    return fallbackStartsAt ? normalizeTime(fallbackStartsAt) : id
  }, [slots])

  const handleCreateProposal = useCallback(async (event: FormEvent) => {
    event.preventDefault()
    if (!token || !assetId || !slotId) return
    setProposing(true)
    setMessage(null)
    clearDraftAction()

    try {
      const action = await requestJson<BookingActionCard>(
        '/api/actions',
        token,
        {
          method: 'POST',
          body: JSON.stringify({
            kind: 'BOOKING_CREATE',
            asset_id: assetId,
            slot_id: slotId,
            idempotency_key: crypto.randomUUID(),
          }),
        },
        { isWrite: true, timeoutMs: 15000 },
      )
      setActionCard(action)
      setMessage(t('선택한 내용을 확인한 뒤 예약 확정을 눌러 주세요.', 'Review the selected details, then confirm the booking.'))
    } catch (error) {
      setMessage(withRequestError(true, error))
    } finally {
      setProposing(false)
    }
  }, [assetId, clearDraftAction, slotId, token])

  const handleManageProposal = useCallback(async (event: FormEvent) => {
    event.preventDefault()
    if (!token || !managedBookingId) return
    const booking = bookings.find((item) => item.id === managedBookingId)
    if (!booking) return

    if (actionKind === 'BOOKING_CANCEL' && !managedBookingId) return
    if (actionKind === 'BOOKING_CHANGE' && !manageSlotId) return

    setProposing(true)
    setMessage(null)
    clearDraftAction()
    try {
      const action = await requestJson<BookingActionCard>(
        '/api/actions',
        token,
        {
          method: 'POST',
          body: JSON.stringify({
            kind: actionKind,
            asset_id: booking.asset_id,
            booking_id: booking.id,
            ...(actionKind === 'BOOKING_CHANGE' ? { slot_id: manageSlotId } : {}),
            idempotency_key: crypto.randomUUID(),
          }),
        },
        { isWrite: true, timeoutMs: 15000 },
      )
      setActionCard(action)
      setMessage(actionKind === 'BOOKING_CHANGE' ? t('변경 제안이 생성되었습니다. 예약 확인에서 확정해 주세요.', 'A change proposal was created. Confirm it in booking review.') : t('취소 제안이 생성되었습니다. 예약 확인에서 확정해 주세요.', 'A cancellation proposal was created. Confirm it in booking review.'))
    } catch (error) {
      setMessage(withRequestError(true, error))
    } finally {
      setProposing(false)
    }
  }, [actionKind, bookings, clearDraftAction, managedBookingId, manageSlotId, token])

  const handleConfirm = useCallback(async () => {
    if (!token || !actionCard || !actionCard.confirmation) return
    setConfirming(true)

    try {
      const confirmed = await requestJson<BookingActionCard>(
        `/api/actions/${actionCard.id}/confirm`,
        token,
        {
          method: 'POST',
          body: JSON.stringify({
            confirmation_id: actionCard.confirmation.id,
            payload_hash: actionCard.payload_hash,
          }),
        },
        { isWrite: true, timeoutMs: 15000 },
      )
      setActionCard(confirmed)
      if (confirmed.status === 'SUCCEEDED') {
        const epoch = bumpRequestEpoch()
        const refreshed = await Promise.all([
          fetchBookings(epoch, token, selectedSubject),
          fetchSlots(epoch, token, selectedSubject),
        ])
        setMessage(refreshed.every(Boolean)
          ? t('요청이 확정되었고 예약 목록 및 방문 시간 목록을 갱신했습니다.', 'The request was confirmed and booking and visit-time lists were refreshed.')
          : t('예약은 확정되었지만 최신 목록을 불러오지 못했습니다. 데이터를 다시 불러와 주세요.', 'The booking was confirmed, but the latest lists could not load. Reload the data.'))
      } else {
        setMessage(t('요청이 접수되었습니다. 상태를 다시 조회해 주세요.', 'The request was received. Check the status again.'))
      }
    } catch (error) {
      setMessage(withRequestError(true, error))
    } finally {
      setConfirming(false)
    }
  }, [actionCard, bumpRequestEpoch, fetchBookings, fetchSlots, selectedSubject, token])

  const activeBookings = useMemo(() => bookings.filter((booking) => booking.status === 'ACTIVE'), [bookings])
  const canConfirm = actionCard?.status === 'NEEDS_CONFIRMATION' && actionCard?.confirmation !== null
  const isBusy = dataLoading || proposing || confirming
  const managedBooking = bookings.find((booking) => booking.id === managedBookingId)

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void fetchAccounts()
  }, [fetchAccounts])

  useEffect(() => {
    if (!selectedAccount) return
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reloadAll()
  }, [reloadAll, selectedAccount])

  useEffect(() => {
    if (selectedAccount?.subject && typeof window !== 'undefined') {
      window.sessionStorage.setItem(ACCOUNT_SESSION_KEY, selectedAccount.subject)
    }
  }, [selectedAccount])

  const activeActionSummary = (() => {
    if (!actionCard) return null

    const managedBooking = actionCard.payload.booking_id ? findBookingLabel(actionCard.payload.booking_id) : null
    const bookingSnapshot = bookings.find((item) => item.id === actionCard.payload.booking_id)
    const assetName = actionCard.payload.asset_id
      ? findAssetLabel({ asset_id: actionCard.payload.asset_id, asset_name: bookingSnapshot?.asset_name })
      : t('선택 없음', 'No selection')
    const snapshotTime = actionCard.payload.slot_starts_at ?? bookingSnapshot?.starts_at
    const slotName = snapshotTime ? normalizeTime(snapshotTime) : findSlotLabel(actionCard.payload.slot_id ?? undefined)
    const actionResult = actionCard.result
      ? t(`결과 ${actionCard.result.status} (예약 ${actionCard.result.booking_id.slice(0, 8)}..., 방문시간 ${findSlotLabel(actionCard.result.slot_id, snapshotTime)})`, `Result ${actionCard.result.status} (booking ${actionCard.result.booking_id.slice(0, 8)}..., visit time ${findSlotLabel(actionCard.result.slot_id, snapshotTime)})`)
      : null

    return {
      kind: actionCard.kind === 'BOOKING_CREATE' ? t('예약 제안', 'Booking proposal') : actionCard.kind === 'BOOKING_CHANGE' ? t('예약 변경 제안', 'Booking change proposal') : t('예약 취소 제안', 'Booking cancellation proposal'),
      labels: [managedBooking ? `${t('예약', 'Booking')} ${managedBooking}` : null, `${t('제품', 'Product')} ${assetName}`, `${t('방문 시간', 'Visit time')} ${slotName}`].filter(Boolean).join(' / '),
      result: actionResult,
      expiresAt: actionCard.confirmation?.expires_at ?? null,
      status: actionCard.status,
      payloadHash: actionCard.payload_hash,
      policyVersion: actionCard.policy_version ?? null,
      actionId: actionCard.id,
    }
  })()

  return (
    <main className="shell booking-panel">
      <header className="masthead">
        <a className="wordmark" href="#top" aria-label={t('ServiceFlow 예약 화면', 'ServiceFlow bookings')}>SF</a>
        <div className="title-block" id="top">
          <p className="eyebrow">{t('방문 및 관리', 'VISIT & CARE')}</p>
          <h1>{t('서비스 예약', 'Service bookings')}</h1>
        </div>
        <span className="phase">{t('방문 일정 관리', 'Visit scheduling')}</span>
      </header>

      <section className="intro">
        <p className="section-label">{t('나에게 맞는 시간', 'A time that works for you')}</p>
        <h2 id="booking-title">{t('방문 예약을 확인하고, 변경·취소하세요.', 'Review, change, or cancel a visit booking.')}</h2>
        <p className="lede">
          {t('제품과 시간을 선택한 뒤 내용을 확인하면 예약이 저장됩니다.', 'Choose a product and time, then review the details to save the booking.')}
          <span role="note" className="dependency-note" aria-label={t('합성 안내', 'Demo notice')}>{t('데모 예약이며 실제 방문은 이루어지지 않습니다.', 'This is a demo booking; no real visit will occur.')}</span>
        </p>
      </section>

      <section className="status-strip">
        <div className={`signal ${selectedAccount ? 'ok' : ''}`}>
          <span className="signal-dot" aria-hidden="true" />
          <div>
            <small>{t('예약 계정', 'Booking account')}</small>
            <strong>{accountsLoading ? t('불러오는 중', 'Loading') : accounts.length === 0 ? t('없음', 'None') : selectedAccount?.customer_name ?? t('선택 필요', 'Selection required')}</strong>
          </div>
        </div>
        <div className="signal">
          <span className="signal-dot" aria-hidden="true" />
          <div>
            <small>{t('전체 예약 기록', 'All booking records')}</small>
            <strong>{dataLoading ? t('갱신 중', 'Refreshing') : `${bookings.length}${t('건', '')}`}</strong>
          </div>
        </div>
        <button className="text-button" type="button" onClick={() => void reloadAll()} disabled={isBusy || !selectedAccount}>{t('데이터 다시 불러오기', 'Reload data')}</button>
      </section>

      <div className="workbench">
        <section className="record-panel" aria-labelledby="booking-form-title">
          <div className="panel-heading">
            <p className="section-label">{t('새 예약', 'NEW APPOINTMENT')}</p>
            <h2 id="booking-form-title">{t('방문 예약하기', 'Book a visit')}</h2>
          </div>
          {!identity && <>
          <label htmlFor="demo-account">{t('실습 계정', 'Practice account')}</label>
          <select
            id="demo-account"
            aria-label={t('합성 계정 선택', 'Select synthetic account')}
            value={selectedAccountIndex}
            onChange={(event) => handleAccountChange(event.target.value)}
            disabled={!!identity || accountsLoading || isBusy}
          >
            {accounts.length === 0
              ? <option value="">{t('계정 없음', 'No accounts')}</option>
              : accounts.map((account, index) => (
                <option value={String(index)} key={account.subject}>
                  [{index}] {account.tenant_name} / {account.customer_name} ({account.subject})
                </option>
              ))
            }
          </select>

          </>}
          <form onSubmit={handleCreateProposal}>
            <div className="panel-heading row-heading">
              <div>
                <p className="section-label">{t('예약 생성', 'Create booking')}</p>
                <h3 id="create-title">{t('제품과 시간을 선택해 주세요', 'Choose a product and time')}</h3>
              </div>
            </div>
            <label htmlFor="asset-id">{t('제품', 'Product')}</label>
            <select
              id="asset-id"
              aria-label={t('예약 제안 제품', 'Booking proposal product')}
              value={assetId}
              onChange={(event) => {
                setAssetId(event.target.value)
                clearDraftAction()
              }}
              disabled={isBusy || assets.length === 0 || !selectedAccount}
            >
              {assets.length === 0
                ? <option value="">{t('사용 가능한 제품 없음', 'No products available')}</option>
                : assets.map((asset) => (
                  <option value={asset.id} key={asset.id}>{asset.name}</option>
                ))}
            </select>

            <label htmlFor="slot-id">{t('방문 시간', 'Visit time')}</label>
            <select
              id="slot-id"
              aria-label={t('예약 제안 방문 시간', 'Booking proposal visit time')}
              value={slotId}
              onChange={(event) => {
                setSlotId(event.target.value)
                clearDraftAction()
              }}
              disabled={isBusy || slots.length === 0 || !selectedAccount}
            >
              {slots.length === 0
                ? <option value="">{t('예약 가능한 방문 시간 없음', 'No visit times available')}</option>
                : slots.map((slot) => (
                  <option value={slot.id} key={slot.id}>{normalizeTime(slot.starts_at)}</option>
                ))}
            </select>
            <div className="form-footer">
              <span className={assets.length === 0 || slots.length === 0 ? 'invalid' : ''}>
                {t('제안', 'Proposal')} {assets.length > 0 && slotId ? t('준비 완료', 'Ready') : t('조건 필요', 'Requirements needed')}
              </span>
              <button className="save-button" type="submit" disabled={isBusy || !token || !assetId || !slotId || !selectedAccount}>
                {proposing ? t('제안 생성 중…', 'Creating proposal…') : t('예약 확인', 'Review booking')}
              </button>
            </div>
          </form>
        </section>

        <section className="records-panel" aria-labelledby="manage-title">
          <div className="panel-heading">
            <p className="section-label">{t('현재 예약', 'Current bookings')}</p>
            <h2 id="manage-title">{t('예약 관리', 'Manage bookings')}</h2>
          </div>

          <label htmlFor="manage-booking-id">{t('변경하거나 취소할 예약', 'Booking to change or cancel')}</label>
          <select
            id="manage-booking-id"
            aria-label={t('활성 예약 선택', 'Select active booking')}
            value={managedBookingId}
            onChange={(event) => {
              setManagedBookingId(event.target.value)
              clearDraftAction()
            }}
            disabled={activeBookings.length === 0 || !selectedAccount || isBusy}
          >
            {activeBookings.length === 0
              ? <option value="">{t('변경 가능한 예약 없음', 'No bookings available to change')}</option>
              : activeBookings.map((booking) => (
                <option value={booking.id} key={booking.id}>
                  {findAssetLabel(booking)} / {findSlotLabel(booking.slot_id, booking.starts_at)}
                </option>
              ))}
          </select>

          <form onSubmit={handleManageProposal}>
            <label>
              <input
                type="radio"
                name="manage-kind"
                value="BOOKING_CHANGE"
                checked={actionKind === 'BOOKING_CHANGE'}
                onChange={() => {
                  setActionKind('BOOKING_CHANGE')
                  clearDraftAction()
                  setManageSlotId('')
                }}
                disabled={!managedBookingId || isBusy}
              />
              {t('변경 제안', 'Change proposal')}
            </label>
            <label>
              <input
                type="radio"
                name="manage-kind"
                value="BOOKING_CANCEL"
                checked={actionKind === 'BOOKING_CANCEL'}
                onChange={() => {
                  setActionKind('BOOKING_CANCEL')
                  clearDraftAction()
                }}
                disabled={!managedBookingId || isBusy}
              />
              {t('취소 제안', 'Cancellation proposal')}
            </label>

            {actionKind === 'BOOKING_CHANGE' && (
              <>
                <label htmlFor="manage-slot-id">{t('변경할 방문 시간', 'New visit time')}</label>
                <select
                  id="manage-slot-id"
                  aria-label={t('변경 방문 시간 선택', 'Select new visit time')}
                  value={manageSlotId}
                  onChange={(event) => {
                    setManageSlotId(event.target.value)
                    clearDraftAction()
                  }}
                  disabled={slots.length === 0 || !managedBookingId || isBusy}
                >
                  <option value="">{t('변경할 시간을 선택하세요', 'Select a time to change to')}</option>
                  {slots
                    .filter((slot) => slot.id !== (managedBooking?.slot_id ?? ''))
                    .map((slot) => (
                      <option value={slot.id} key={slot.id}>{normalizeTime(slot.starts_at)}</option>
                    ))}
                </select>
              </>
            )}

            <div className="form-footer">
              <span className={actionKind === 'BOOKING_CHANGE' && !manageSlotId ? 'invalid' : ''}>
                {actionKind === 'BOOKING_CHANGE' ? t('변경: 대상 방문 시간을 선택해 주세요.', 'Change: select the target visit time.') : t('취소 제안은 예약만 선택하면 됩니다.', 'For cancellation, select only a booking.')}
              </span>
              <button className="icon-button" type="submit" disabled={isBusy || !managedBookingId || !selectedAccount || (actionKind === 'BOOKING_CHANGE' && !manageSlotId)}>
                {actionKind === 'BOOKING_CHANGE' ? t('변경 제안', 'Change proposal') : t('취소 제안', 'Cancellation proposal')}
              </button>
            </div>
          </form>

          {message && <p className="message" role="status">{localizeMessage(message)}</p>}
        </section>
      </div>

      {activeActionSummary && (
        <section className="architecture" aria-labelledby="action-title">
          <div>
            <p className="section-label">{t('마지막으로 확인해 주세요', 'Final review')}</p>
            <h2 id="action-title">{t('예약 확인', 'Confirm booking')}</h2>
          </div>
          <div className="flow-list">
            <ul>
              <li>
                <strong>{activeActionSummary.kind}</strong>
                <p>{activeActionSummary.labels}</p>
                <p>{t('상태:', 'Status:')} {activeActionSummary.status === 'SUCCEEDED' ? t('확정 완료', 'Confirmed') : t('고객 확인 대기', 'Awaiting customer confirmation')}</p>
                <p>{t('만료:', 'Expires:')} {activeActionSummary.expiresAt ? normalizeTime(activeActionSummary.expiresAt) : t('만료 정보 없음', 'No expiry information')}</p>
                {activeActionSummary.result && <p>{activeActionSummary.result}</p>}
                <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                  <button
                    className="save-button"
                    type="button"
                    onClick={() => void handleConfirm()}
                    disabled={!canConfirm || confirming}
                  >
                    {confirming ? t('확정 중…', 'Confirming…') : t('예약 확정', 'Confirm booking')}
                  </button>
                  <button
                    className="text-button"
                    type="button"
                    onClick={() => setActionCard(null)}
                    disabled={confirming}
                  >
                    {t('다시 선택', 'Choose again')}
                  </button>
                </div>
                <details>
                  <summary>{t('개발자 상세 보기', 'Developer details')}</summary>
                  <ul>
                    <li>{t('확인 ID:', 'Confirmation ID:')} {activeActionSummary.actionId}</li>
                    <li>payload hash: {activeActionSummary.payloadHash}</li>
                    {activeActionSummary.policyVersion && <li>policy_version: {activeActionSummary.policyVersion}</li>}
                  </ul>
                </details>
              </li>
            </ul>
          </div>
        </section>
      )}

      <section className="records-panel" aria-labelledby="booking-list-title">
        <div className="panel-heading row-heading">
          <div>
            <p className="section-label">{t('저장된 예약', 'Saved bookings')}</p>
            <h2 id="booking-list-title">{t('예약 확인 목록', 'Booking list')}</h2>
          </div>
          <button className="icon-button" type="button" onClick={() => void reloadAll()} disabled={isBusy || !selectedAccount} aria-label={t('예약 목록 새로고침', 'Refresh booking list')}>↻</button>
        </div>
        {bookings.length === 0 && <p className="state-copy">{t('현재 예약이 없습니다.', 'There are no current bookings.')}</p>}
        <ul className="record-list" aria-label={t('예약 목록', 'Booking list')}>
          {bookings.map((booking) => (
            <li key={booking.id}>
              <p>{booking.status === 'ACTIVE' ? t('예약됨', 'Booked') : t('취소됨', 'Cancelled')}</p>
              <small>
                {findAssetLabel(booking)} / {findSlotLabel(booking.slot_id, booking.starts_at)}
              </small>
            </li>
          ))}
        </ul>
      </section>

      <footer>
        {t('실습용 예약입니다. 실제 방문 서비스는 제공되지 않습니다.', 'This is a practice booking. No real visit service is provided.')}
      </footer>
    </main>
  )
}
