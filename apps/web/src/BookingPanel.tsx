import { apiFetch, type CustomerIdentity } from './session'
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

const POLL_TEXT = '처리 결과를 확인하지 못했습니다. 상태를 다시 조회해 주세요.'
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
  return new Intl.DateTimeFormat('ko-KR', {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: 'Asia/Seoul',
  }).format(date)
}

function parseDetail(detail: ApiDetail | undefined): string {
  if (detail === undefined) return '요청 처리 중 오류가 발생했습니다.'
  if (typeof detail === 'string') return detail
  if (detail.code === 'booking_conflict') return '이미 예약된 제품이거나 다른 예약이 있는 시간입니다. 기존 예약을 변경하거나 다른 시간을 선택해 주세요.'
  if (typeof detail.message === 'string' && detail.message.length > 0) return detail.message
  if (typeof detail.code === 'string' && detail.code.length > 0) return detail.code
  return '요청 처리 중 오류가 발생했습니다.'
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
      return POLL_TEXT
    }
    return error.userMessage
  }
  if (error instanceof TypeError) {
    return isWrite ? POLL_TEXT : '요청을 보내지 못했습니다.'
  }
  if (error instanceof Error) {
    return error.message
  }
  return isWrite ? POLL_TEXT : '알 수 없는 오류가 발생했습니다.'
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
      throw new RequestError('parse', '응답 형식을 읽지 못했습니다.')
    }
  } catch (error) {
    if (error instanceof RequestError) {
      throw error
    }

    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new RequestError('timeout', options?.isWrite
        ? POLL_TEXT
        : '요청이 처리되지 않아 시간 초과했습니다. 잠시 후 다시 시도해 주세요.')
    }

    throw new RequestError(
      'network',
      options?.isWrite
        ? POLL_TEXT
        : '요청을 보내지 못했습니다. 네트워크 연결을 확인해 주세요.',
    )
  }
}

export default function BookingPanel({ identity }: { identity?: CustomerIdentity }) {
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
      setMessage(`계정 목록을 불러오지 못했습니다: ${withRequestError(false, error)}`)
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
      setMessage(`자산을 불러오지 못했습니다: ${withRequestError(false, error)}`)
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
      setMessage(`방문 시간을 불러오지 못했습니다: ${withRequestError(false, error)}`)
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
      setMessage(`예약을 불러오지 못했습니다: ${withRequestError(false, error)}`)
      setBookings([])
      setManagedBookingId('')
      setManageSlotId('')
      return false
    }
  }, [token, selectedSubject])

  const reloadAll = useCallback(async () => {
    if (!token || !selectedSubject) {
      setMessage(tokenMissingMessage)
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
      setMessage(`데이터를 불러오지 못했습니다: ${withRequestError(false, error)}`)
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
    return `${booking.asset_name ?? '제품'} · ${booking.starts_at ? normalizeTime(booking.starts_at) : '방문 시간 확인 필요'} · ${booking.status === 'ACTIVE' ? '예약됨' : '취소됨'}`
  }, [bookings])

  const findAssetLabel = useCallback((booking: { asset_id: string; asset_name?: string } | Booking) => {
    return booking.asset_name || assets.find((asset) => asset.id === booking.asset_id)?.name || booking.asset_id
  }, [assets])

  const findSlotLabel = useCallback((id: string | undefined, fallbackStartsAt?: string) => {
    if (!id && !fallbackStartsAt) return '선택 없음'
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
      setMessage('선택한 내용을 확인한 뒤 예약 확정을 눌러 주세요.')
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
      setMessage(`${actionKind === 'BOOKING_CHANGE' ? '변경' : '취소'} 제안이 생성되었습니다. 예약 확인에서 확정해 주세요.`)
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
          ? '요청이 확정되었고 예약 목록 및 방문 시간 목록을 갱신했습니다.'
          : '예약은 확정되었지만 최신 목록을 불러오지 못했습니다. 데이터를 다시 불러와 주세요.')
      } else {
        setMessage('요청이 접수되었습니다. 상태를 다시 조회해 주세요.')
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

  const activeActionSummary = useMemo(() => {
    if (!actionCard) return null

    const managedBooking = actionCard.payload.booking_id ? findBookingLabel(actionCard.payload.booking_id) : null
    const bookingSnapshot = bookings.find((item) => item.id === actionCard.payload.booking_id)
    const assetName = actionCard.payload.asset_id
      ? findAssetLabel({ asset_id: actionCard.payload.asset_id, asset_name: bookingSnapshot?.asset_name })
      : '선택 없음'
    const snapshotTime = actionCard.payload.slot_starts_at ?? bookingSnapshot?.starts_at
    const slotName = snapshotTime ? normalizeTime(snapshotTime) : findSlotLabel(actionCard.payload.slot_id ?? undefined)
    const actionResult = actionCard.result
      ? `결과 ${actionCard.result.status} (예약 ${actionCard.result.booking_id.slice(0, 8)}..., 방문시간 ${findSlotLabel(actionCard.result.slot_id, snapshotTime)})`
      : null

    return {
      kind: actionCard.kind === 'BOOKING_CREATE' ? '예약 제안' : actionCard.kind === 'BOOKING_CHANGE' ? '예약 변경 제안' : '예약 취소 제안',
      labels: [managedBooking ? `예약 ${managedBooking}` : null, `제품 ${assetName}`, `방문 시간 ${slotName}`].filter(Boolean).join(' / '),
      result: actionResult,
      expiresAt: actionCard.confirmation?.expires_at ?? null,
      status: actionCard.status,
      payloadHash: actionCard.payload_hash,
      policyVersion: actionCard.policy_version ?? null,
      actionId: actionCard.id,
    }
  }, [actionCard, bookings, findAssetLabel, findBookingLabel, findSlotLabel])

  return (
    <main className="shell booking-panel">
      <header className="masthead">
        <a className="wordmark" href="#top" aria-label="ServiceFlow 예약 화면">SF</a>
        <div className="title-block" id="top">
          <p className="eyebrow">VISIT & CARE</p>
          <h1>서비스 예약</h1>
        </div>
        <span className="phase">방문 일정 관리</span>
      </header>

      <section className="intro">
        <p className="section-label">나에게 맞는 시간</p>
        <h2 id="booking-title">방문 예약을 확인하고, 변경·취소하세요.</h2>
        <p className="lede">
          제품과 시간을 선택한 뒤 내용을 확인하면 예약이 저장됩니다.
          <span role="note" className="dependency-note" aria-label="합성 안내">데모 예약이며 실제 방문은 이루어지지 않습니다.</span>
        </p>
      </section>

      <section className="status-strip">
        <div className={`signal ${selectedAccount ? 'ok' : ''}`}>
          <span className="signal-dot" aria-hidden="true" />
          <div>
            <small>예약 계정</small>
            <strong>{accountsLoading ? '불러오는 중' : accounts.length === 0 ? '없음' : selectedAccount?.customer_name ?? '선택 필요'}</strong>
          </div>
        </div>
        <div className="signal">
          <span className="signal-dot" aria-hidden="true" />
          <div>
            <small>전체 예약 기록</small>
            <strong>{dataLoading ? '갱신 중' : `${bookings.length}건`}</strong>
          </div>
        </div>
        <button className="text-button" type="button" onClick={() => void reloadAll()} disabled={isBusy || !selectedAccount}>데이터 다시 불러오기</button>
      </section>

      <div className="workbench">
        <section className="record-panel" aria-labelledby="booking-form-title">
          <div className="panel-heading">
            <p className="section-label">NEW APPOINTMENT</p>
            <h2 id="booking-form-title">방문 예약하기</h2>
          </div>
          {!identity && <>
          <label htmlFor="demo-account">실습 계정</label>
          <select
            id="demo-account"
            aria-label="합성 계정 선택"
            value={selectedAccountIndex}
            onChange={(event) => handleAccountChange(event.target.value)}
            disabled={!!identity || accountsLoading || isBusy}
          >
            {accounts.length === 0
              ? <option value="">계정 없음</option>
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
                <p className="section-label">예약 생성</p>
                <h3 id="create-title">제품과 시간을 선택해 주세요</h3>
              </div>
            </div>
            <label htmlFor="asset-id">제품</label>
            <select
              id="asset-id"
              aria-label="예약 제안 제품"
              value={assetId}
              onChange={(event) => {
                setAssetId(event.target.value)
                clearDraftAction()
              }}
              disabled={isBusy || assets.length === 0 || !selectedAccount}
            >
              {assets.length === 0
                ? <option value="">사용 가능한 제품 없음</option>
                : assets.map((asset) => (
                  <option value={asset.id} key={asset.id}>{asset.name}</option>
                ))}
            </select>

            <label htmlFor="slot-id">방문 시간</label>
            <select
              id="slot-id"
              aria-label="예약 제안 방문 시간"
              value={slotId}
              onChange={(event) => {
                setSlotId(event.target.value)
                clearDraftAction()
              }}
              disabled={isBusy || slots.length === 0 || !selectedAccount}
            >
              {slots.length === 0
                ? <option value="">예약 가능한 방문 시간 없음</option>
                : slots.map((slot) => (
                  <option value={slot.id} key={slot.id}>{normalizeTime(slot.starts_at)}</option>
                ))}
            </select>
            <div className="form-footer">
              <span className={assets.length === 0 || slots.length === 0 ? 'invalid' : ''}>
                제안 {assets.length > 0 && slotId ? '준비 완료' : '조건 필요'}
              </span>
              <button className="save-button" type="submit" disabled={isBusy || !token || !assetId || !slotId || !selectedAccount}>
                {proposing ? '제안 생성 중…' : '예약 확인'}
              </button>
            </div>
          </form>
        </section>

        <section className="records-panel" aria-labelledby="manage-title">
          <div className="panel-heading">
            <p className="section-label">현재 예약</p>
            <h2 id="manage-title">예약 관리</h2>
          </div>

          <label htmlFor="manage-booking-id">변경하거나 취소할 예약</label>
          <select
            id="manage-booking-id"
            aria-label="활성 예약 선택"
            value={managedBookingId}
            onChange={(event) => {
              setManagedBookingId(event.target.value)
              clearDraftAction()
            }}
            disabled={activeBookings.length === 0 || !selectedAccount || isBusy}
          >
            {activeBookings.length === 0
              ? <option value="">변경 가능한 예약 없음</option>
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
              변경 제안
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
              취소 제안
            </label>

            {actionKind === 'BOOKING_CHANGE' && (
              <>
                <label htmlFor="manage-slot-id">변경할 방문 시간</label>
                <select
                  id="manage-slot-id"
                  aria-label="변경 방문 시간 선택"
                  value={manageSlotId}
                  onChange={(event) => {
                    setManageSlotId(event.target.value)
                    clearDraftAction()
                  }}
                  disabled={slots.length === 0 || !managedBookingId || isBusy}
                >
                  <option value="">변경할 시간을 선택하세요</option>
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
                {actionKind === 'BOOKING_CHANGE' ? '변경: 대상 방문 시간을 선택해 주세요.' : '취소 제안은 예약만 선택하면 됩니다.'}
              </span>
              <button className="icon-button" type="submit" disabled={isBusy || !managedBookingId || !selectedAccount || (actionKind === 'BOOKING_CHANGE' && !manageSlotId)}>
                {actionKind === 'BOOKING_CHANGE' ? '변경 제안' : '취소 제안'}
              </button>
            </div>
          </form>

          {message && <p className="message" role="status">{message}</p>}
        </section>
      </div>

      {activeActionSummary && (
        <section className="architecture" aria-labelledby="action-title">
          <div>
            <p className="section-label">마지막으로 확인해 주세요</p>
            <h2 id="action-title">예약 확인</h2>
          </div>
          <div className="flow-list">
            <ul>
              <li>
                <strong>{activeActionSummary.kind}</strong>
                <p>{activeActionSummary.labels}</p>
                <p>상태: {activeActionSummary.status === 'SUCCEEDED' ? '확정 완료' : '고객 확인 대기'}</p>
                <p>만료: {activeActionSummary.expiresAt ? normalizeTime(activeActionSummary.expiresAt) : '만료 정보 없음'}</p>
                {activeActionSummary.result && <p>{activeActionSummary.result}</p>}
                <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                  <button
                    className="save-button"
                    type="button"
                    onClick={() => void handleConfirm()}
                    disabled={!canConfirm || confirming}
                  >
                    {confirming ? '확정 중…' : '예약 확정'}
                  </button>
                  <button
                    className="text-button"
                    type="button"
                    onClick={() => setActionCard(null)}
                    disabled={confirming}
                  >
                    다시 선택
                  </button>
                </div>
                <details>
                  <summary>개발자 상세 보기</summary>
                  <ul>
                    <li>확인 ID: {activeActionSummary.actionId}</li>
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
            <p className="section-label">저장된 예약</p>
            <h2 id="booking-list-title">예약 확인 목록</h2>
          </div>
          <button className="icon-button" type="button" onClick={() => void reloadAll()} disabled={isBusy || !selectedAccount} aria-label="예약 목록 새로고침">↻</button>
        </div>
        {bookings.length === 0 && <p className="state-copy">현재 예약이 없습니다.</p>}
        <ul className="record-list" aria-label="예약 목록">
          {bookings.map((booking) => (
            <li key={booking.id}>
              <p>{booking.status === 'ACTIVE' ? '예약됨' : '취소됨'}</p>
              <small>
                {findAssetLabel(booking)} / {findSlotLabel(booking.slot_id, booking.starts_at)}
              </small>
            </li>
          ))}
        </ul>
      </section>

      <footer>
        실습용 예약입니다. 실제 방문 서비스는 제공되지 않습니다.
      </footer>
    </main>
  )
}
