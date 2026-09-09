import { apiFetch, type CustomerIdentity } from './session'
import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react'

type ApiDetail = { code?: string; message?: string } | string
type ApiResponseError = { detail: ApiDetail } | Record<string, unknown>

type DemoAccount = {
  subject: string
  token: string
  tenant_id: string
  customer_id: string
  customer_name: string
  tenant_name: string
}

type ConversationSummary = {
  id: string
  status: 'ACTIVE' | 'NEEDS_HUMAN'
  version: number
  created_at: string
}

type ConversationTurnStatus = 'PROCESSING' | 'COMPLETED' | 'FAILED'
type ConversationTurn = {
  id: string
  user_text: string
  assistant_text: string
  status: ConversationTurnStatus
  action_id?: string | null
  action?: PendingAction | null
}

type ActionPayload = {
  kind: 'BOOKING_CREATE' | 'BOOKING_CHANGE' | 'BOOKING_CANCEL' | 'PART_REPLACEMENT'
  asset_id?: string | null
  slot_id?: string | null
  booking_id?: string | null
  part?: string
  destination?: string
  slot_starts_at?: string | null
}
type ActionConfirmation = {
  id: string
  expires_at: string
  consumed_at: string | null
}

type ActionResult = {
  booking_id?: string
  replacement_id?: string
  external_id?: string | null
  asset_id?: string
  slot_id?: string
  status: string
  version?: number
}

type PendingAction = {
  id: string
  kind: 'BOOKING_CREATE' | 'BOOKING_CHANGE' | 'BOOKING_CANCEL' | 'PART_REPLACEMENT'
  status: 'NEEDS_CONFIRMATION' | 'SUCCEEDED' | 'QUEUED' | 'EXECUTING' | 'UNKNOWN_EXTERNAL_RESULT' | 'FAILED' | 'NEEDS_HUMAN'
  payload: ActionPayload
  payload_hash: string
  confirmation: ActionConfirmation | null
  result: ActionResult | null
}

type ConversationView = {
  id: string
  status: 'ACTIVE' | 'NEEDS_HUMAN'
  version: number
  handoff_reason: string | null
  turns: ConversationTurn[]
  pending_action: PendingAction | null
}

type LlmStatus = {
  mode: string
  model: string
  reasoning: string
  calls: number
  max_calls: number | null
  charged_or_reserved_usd: number
  budget_usd: number
  remaining_usd: number
}

type RequestOptions = {
  isWrite?: boolean
  timeoutMs?: number
}

type Asset = {
  id: string
  name: string
}

type Booking = {
  id: string
  asset_id: string
  slot_id: string
  status: 'ACTIVE' | 'CANCELLED'
  version: number
  asset_name: string
  starts_at: string
}

const ACCOUNT_SESSION_KEY = 's2_conversation_selected_subject'
const CONVERSATION_SESSION_PREFIX = 's2_conversation_selected_id:'
const POLL_TEXT = '처리 결과를 확인하지 못했습니다. 같은 메시지로 재시도하면 중복 처리 없이 저장된 결과를 확인합니다.'
const WRITE_UNCERTAIN_TEXT = '서버에서 메시지를 처리 중입니다. 잠시 후 같은 메시지로 재조회해 주세요.'
const NO_ACCOUNT_TEXT = '계정을 먼저 선택해 주세요.'
const WRITE_TIMEOUT_MS = 35_000

class RequestError extends Error {
  constructor(
    public code: 'network' | 'timeout' | 'http' | 'parse',
    public userMessage: string,
  ) {
    super(userMessage)
  }
}

function parseDetail(detail: ApiDetail | undefined): string {
  if (detail === undefined) return '요청을 처리하지 못했습니다.'
  if (typeof detail === 'string') return detail
  if (typeof detail.message === 'string' && detail.message.length > 0) return detail.message
  if (typeof detail.code === 'string' && detail.code.length > 0) return detail.code
  return '요청을 처리하지 못했습니다.'
}

async function readErrorMessage(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as ApiResponseError
    if (typeof body === 'object' && body !== null) {
      if ('detail' in body) {
        return parseDetail(body.detail as ApiDetail)
      }
      if ('message' in body) {
        return parseDetail((body as { message?: ApiDetail }).message)
      }
    }
    return `${response.status} ${response.statusText}`.trim() || '요청 처리 중 오류가 발생했습니다.'
  } catch {
    return `${response.status} ${response.statusText}`.trim() || '요청 처리 중 오류가 발생했습니다.'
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
    return isWrite ? WRITE_UNCERTAIN_TEXT : '요청을 보내지 못했습니다.'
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
      throw new RequestError(
        'timeout',
        options?.isWrite
          ? POLL_TEXT
          : '요청이 처리되지 않아 시간 초과했습니다. 잠시 후 다시 시도해 주세요.',
      )
    }

    throw new RequestError(
      'network',
      options?.isWrite
        ? POLL_TEXT
        : '요청을 보내지 못했습니다. 네트워크 연결을 확인해 주세요.',
    )
  }
}

function formatUsd(value: number) {
  try {
    return `${Math.max(value, 0).toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 4 })}`
  } catch {
    return `${value}`
  }
}

function formatTime(value: string) {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat('ko-KR', {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: 'Asia/Seoul',
  }).format(date)
}

function actionSummary(action: PendingAction) {
  const scope = action.kind === 'PART_REPLACEMENT' ? '부품 교체' : action.kind === 'BOOKING_CREATE' ? '예약 생성' : action.kind === 'BOOKING_CHANGE' ? '예약 변경' : '예약 취소'
  return scope
}

function replacementStatus(status: string) {
  const labels: Record<string, string> = {
    QUEUED: '교체 접수 대기 — 재고 확보됨', EXECUTING: '외부 접수 확인 중',
    UNKNOWN_EXTERNAL_RESULT: '접수 결과 확인 중 — 재고 유지', SUCCEEDED: '가짜 배송 접수 완료',
    FAILED: '접수 거절 확인 — 재고 반환됨', NEEDS_HUMAN: '담당자 확인 필요 — 재고 유지',
  }
  return labels[status] ?? '교체 내용 확인 필요'
}

function conversationStatusLabel(status: ConversationSummary['status']) {
  return status === 'NEEDS_HUMAN' ? '상담원 확인 중' : '상담 진행 가능'
}

function actionResultLabel(action: PendingAction) {
  if (action.kind === 'PART_REPLACEMENT') return replacementStatus(action.status)
  if (action.status !== 'SUCCEEDED') {
    return action.status === 'FAILED' ? '요청을 완료하지 못했습니다' : '처리 상태를 확인하는 중입니다'
  }
  return action.result?.status === 'CANCELLED' ? '예약 취소가 완료되었습니다' : '예약이 저장되었습니다'
}

function buildConversationStorageKey(subject: string) {
  return `${CONVERSATION_SESSION_PREFIX}${subject}`
}

export default function ConversationPanel({ identity }: { identity?: CustomerIdentity }) {
  const [accounts, setAccounts] = useState<DemoAccount[]>([])
  const [accountsLoading, setAccountsLoading] = useState(false)
  const [selectedAccountIndex, setSelectedAccountIndex] = useState('')
  const selectedAccount = useMemo(() => accounts[Number(selectedAccountIndex)] ?? null, [accounts, selectedAccountIndex])

  const [conversations, setConversations] = useState<ConversationSummary[]>([])
  const [selectedConversationId, setSelectedConversationId] = useState('')
  const [conversation, setConversation] = useState<ConversationView | null>(null)

  const [assets, setAssets] = useState<Asset[]>([])
  const [bookings, setBookings] = useState<Booking[]>([])

  const [llmStatus, setLlmStatus] = useState<LlmStatus | null>(null)

  const [messageDraft, setMessageDraft] = useState('')
  const [uiMessage, setUiMessage] = useState<string | null>(null)

  const [isLoading, setIsLoading] = useState(false)
  const [isCreatingConversation, setIsCreatingConversation] = useState(false)
  const [isSendingMessage, setIsSendingMessage] = useState(false)
  const [isConfirming, setIsConfirming] = useState(false)
  const [isHandoffing, setIsHandoffing] = useState(false)

  const [messageKey, setMessageKey] = useState('')
  const [messageFingerprint, setMessageFingerprint] = useState('')
  const [localEditsAfterPending, setLocalEditsAfterPending] = useState(false)
  const [resolvedActionById, setResolvedActionById] = useState<Record<string, PendingAction>>({})

  const requestEpoch = useRef(0)
  const chatScrollRef = useRef<HTMLOListElement | null>(null)
  const latestResponseRef = useRef<HTMLParagraphElement | null>(null)
  const messageInputRef = useRef<HTMLTextAreaElement | null>(null)
  const shouldFollowLatestRef = useRef(true)
  const conversationSwitchRef = useRef(false)

  const token = selectedAccount?.token
  const selectedSubject = selectedAccount?.subject ?? null

  const isNeedsHuman = conversation?.status === 'NEEDS_HUMAN'
  const isComposerDisabled = isSendingMessage || isNeedsHuman || isLoading || isCreatingConversation || isHandoffing || isConfirming

  const bumpEpoch = useCallback(() => {
    requestEpoch.current += 1
    return requestEpoch.current
  }, [])

  const canWriteMessage = useMemo(() => {
    if (!token || !selectedConversationId || isNeedsHuman || isSendingMessage || isCreatingConversation || isConfirming || isHandoffing || isLoading) return false
    if (messageDraft.trim().length === 0) return false
    return true
  }, [isConfirming, isCreatingConversation, isHandoffing, isLoading, isNeedsHuman, isSendingMessage, messageDraft, selectedConversationId, token])

  const canConfirmPending = !!conversation?.pending_action
    && !isConfirming
    && !isHandoffing
    && !isSendingMessage
    && !isLoading
    && !isNeedsHuman
    && conversation.pending_action.status === 'NEEDS_CONFIRMATION'
    && !localEditsAfterPending

  const canRefresh = !isLoading && !accountsLoading && !isSendingMessage && !isCreatingConversation && !isHandoffing && !isConfirming

  const selectedConversationSummary = useMemo(() => conversations.find((item) => item.id === selectedConversationId) ?? null, [conversations, selectedConversationId])

  const selectedConversationActionResult = useMemo(() => {
    if (!conversation) return null
    const persistedAction = [...conversation.turns].reverse().find(
      (row) => row.action && row.action.status !== 'NEEDS_CONFIRMATION',
    )?.action ?? null
    if (persistedAction) {
      return persistedAction
    }

    const resolvedById = conversation.turns
      .map((row) => (row.action_id ? resolvedActionById[row.action_id] : null))
      .find((item) => item && item.status !== 'NEEDS_CONFIRMATION')

    return resolvedById ?? null
  }, [conversation, resolvedActionById])

  const restoreSelectedConversation = useCallback((requestSubject: string, list: ConversationSummary[], requestConversationId?: string | null) => {
    const directPick = requestConversationId && list.find((item) => item.id === requestConversationId)
    if (directPick) {
      return directPick.id
    }

    const savedId = window.sessionStorage.getItem(buildConversationStorageKey(requestSubject))
    const saved = savedId ? list.find((item) => item.id === savedId) : null
    if (saved) {
      return saved.id
    }

    return list[0]?.id ?? ''
  }, [])

  const loadConversations = useCallback(async (
    epoch = requestEpoch.current,
    requestToken = token,
    requestSubject = selectedSubject,
    requestConversationId: string | null | undefined,
  ) => {
    if (!requestToken || !requestSubject) return ''

    const result = await requestJson<ConversationSummary[]>('/api/conversations', requestToken, { method: 'GET' }, { timeoutMs: 12000 })
    if (epoch !== requestEpoch.current || requestToken !== token || requestSubject !== selectedSubject) return ''

    setConversations(result)

    const selected = restoreSelectedConversation(requestSubject, result, requestConversationId)
    setSelectedConversationId(selected)
    if (selected && typeof window !== 'undefined') {
      window.sessionStorage.setItem(buildConversationStorageKey(requestSubject), selected)
    }

    if (!selected) {
      setConversation(null)
      setResolvedActionById({})
    }

    return selected
  }, [restoreSelectedConversation, selectedSubject, token])

  const loadConversation = useCallback(async (conversationId: string, epoch = requestEpoch.current, requestToken = token, requestSubject = selectedSubject) => {
    if (!requestToken || !requestSubject || !conversationId) return

    const view = await requestJson<ConversationView>(`/api/conversations/${conversationId}`, requestToken, { method: 'GET' }, { timeoutMs: 12000 })
    if (epoch !== requestEpoch.current || requestToken !== token || requestSubject !== selectedSubject) return

    setConversation(view)
    setConversations((current) => current.map((item) => (
      item.id === view.id ? { ...item, version: view.version, status: view.status } : item
    )))
  }, [selectedSubject, token])

  const loadLlmStatus = useCallback(async (epoch = requestEpoch.current, requestToken = token, requestSubject = selectedSubject) => {
    if (!requestToken || !requestSubject) {
      if (epoch === requestEpoch.current) {
        setLlmStatus(null)
      }
      return
    }

    const status = await requestJson<LlmStatus>('/api/llm/status', requestToken, { method: 'GET' }, { timeoutMs: 12000 })
    if (epoch !== requestEpoch.current || requestToken !== token || requestSubject !== selectedSubject) return
    setLlmStatus(status)
  }, [selectedSubject, token])

  const fetchAssets = useCallback(async (epoch = requestEpoch.current, requestToken = token, requestSubject = selectedSubject) => {
    if (!requestToken || !requestSubject) return
    try {
      const result = await requestJson<Asset[]>('/api/assets', requestToken, { method: 'GET' }, { isWrite: false, timeoutMs: 12000 })
      if (epoch !== requestEpoch.current || requestToken !== token || requestSubject !== selectedSubject) return
      setAssets(result)
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setAssets([])
      setUiMessage(`상품 정보를 불러오지 못했습니다: ${withRequestError(false, error)}`)
    }
  }, [selectedSubject, token])

  const fetchBookings = useCallback(async (epoch = requestEpoch.current, requestToken = token, requestSubject = selectedSubject) => {
    if (!requestToken || !requestSubject) {
      setBookings([])
      return
    }

    try {
      const result = await requestJson<Booking[]>('/api/bookings', requestToken, { method: 'GET' }, { isWrite: false, timeoutMs: 12000 })
      if (epoch !== requestEpoch.current || requestToken !== token || requestSubject !== selectedSubject) return
      setBookings(result)
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setBookings([])
      setUiMessage(`예약 정보를 불러오지 못했습니다: ${withRequestError(false, error)}`)
    }
  }, [selectedSubject, token])

  const fetchAccounts = useCallback(async () => {
    const epoch = bumpEpoch()
    setAccountsLoading(true)
    setUiMessage(null)

    try {
      const result = identity ? [identity] : await requestJson<DemoAccount[]>('/api/demo/accounts', undefined, { method: 'GET' })
      if (epoch !== requestEpoch.current) return
      setAccounts(result)

      const target = window.sessionStorage.getItem(ACCOUNT_SESSION_KEY)
      const chosen = target ? result.find((account) => account.subject === target) : result[0]
      setSelectedAccountIndex(chosen ? String(result.indexOf(chosen)) : result.length > 0 ? '0' : '')
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setAccounts([])
      setSelectedAccountIndex('')
      setConversations([])
      setSelectedConversationId('')
      setConversation(null)
      setUiMessage(`계정 목록을 불러오지 못했습니다: ${withRequestError(false, error)}`)
    } finally {
      if (epoch === requestEpoch.current) {
        setAccountsLoading(false)
      }
    }
  }, [bumpEpoch, identity])

  const loadBundle = useCallback(async (conversationId: string | null = null) => {
    if (!selectedAccount || !token || !selectedSubject) {
      setConversations([])
      setSelectedConversationId('')
      setConversation(null)
      return
    }

    const epoch = bumpEpoch()
    setIsLoading(true)
    setUiMessage(null)

    try {
      const loadedConversationId = await loadConversations(epoch, token, selectedSubject, conversationId)
      await Promise.all([
        loadLlmStatus(epoch, token, selectedSubject),
        fetchAssets(epoch, token, selectedSubject),
        fetchBookings(epoch, token, selectedSubject),
      ])

      if (loadedConversationId) {
        await loadConversation(loadedConversationId, epoch, token, selectedSubject)
      }
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setUiMessage(`대화 목록을 불러오지 못했습니다: ${withRequestError(false, error)}`)
      setConversation(null)
      setConversations([])
      setSelectedConversationId('')
    } finally {
      if (epoch === requestEpoch.current) {
        setIsLoading(false)
      }
    }
  }, [fetchAssets, fetchBookings, loadConversations, loadConversation, loadLlmStatus, selectedAccount, selectedSubject, token, bumpEpoch])

  const handleAccountChange = useCallback((value: string) => {
    const nextIndex = value === '' ? '' : String(value)
    if (nextIndex === selectedAccountIndex) return

    const nextSelected = nextIndex === '' ? null : accounts[Number(nextIndex)]

    bumpEpoch()
    shouldFollowLatestRef.current = true
    conversationSwitchRef.current = true
    setSelectedAccountIndex(nextIndex)
    setIsSendingMessage(false)
    setIsConfirming(false)
    setConversations([])
    setSelectedConversationId('')
    setConversation(null)
    setAssets([])
    setBookings([])
    setLlmStatus(null)
    setUiMessage(null)
    setMessageDraft('')
    setMessageKey('')
    setMessageFingerprint('')
    setLocalEditsAfterPending(false)
    setResolvedActionById({})

    if (typeof window !== 'undefined') {
      if (nextSelected?.subject) {
        window.sessionStorage.setItem(ACCOUNT_SESSION_KEY, nextSelected.subject)
      } else {
        window.sessionStorage.removeItem(ACCOUNT_SESSION_KEY)
      }
    }
  }, [accounts, bumpEpoch, selectedAccountIndex])

  const createConversation = useCallback(async () => {
    if (!token || !selectedAccount) return

    const epoch = bumpEpoch()
    setIsCreatingConversation(true)
    setUiMessage(null)
    setMessageDraft('')
    setMessageKey('')
    setMessageFingerprint('')
    setLocalEditsAfterPending(false)

    try {
      const view = await requestJson<ConversationView>('/api/conversations', token, {
        method: 'POST',
        body: JSON.stringify({}),
      }, { isWrite: true, timeoutMs: 12000 })
      if (epoch !== requestEpoch.current) return

      shouldFollowLatestRef.current = true
      conversationSwitchRef.current = true
      const nextId = view.id
      setConversations((current) => {
        const exists = current.some((item) => item.id === view.id)
        if (exists) return current
        return [{ id: view.id, status: view.status, version: view.version, created_at: new Date().toISOString() }, ...current]
      })
      setConversation(view)
      setSelectedConversationId(nextId)
      if (typeof window !== 'undefined' && selectedSubject) {
        window.sessionStorage.setItem(buildConversationStorageKey(selectedSubject), nextId)
      }
      setUiMessage('새 대화를 시작했습니다.')
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setUiMessage(`새 대화를 만들지 못했습니다: ${withRequestError(true, error)}`)
    } finally {
      if (epoch === requestEpoch.current) {
        setIsCreatingConversation(false)
      }
    }
  }, [selectedAccount, selectedSubject, token, bumpEpoch])

  const findAssetName = useCallback((assetId: string | null | undefined) => {
    if (!assetId) return '상품 미지정'
    return assets.find((item) => item.id === assetId)?.name ?? '알 수 없는 상품'
  }, [assets])

  const findSlotTime = useCallback((slotId: string | null | undefined, fallbackStartsAt?: string | null, bookingId?: string | null) => {
    if (fallbackStartsAt) {
      return formatTime(fallbackStartsAt)
    }

    const bookingMatch = bookings.find((item) => item.id === bookingId || item.slot_id === slotId)
    if (bookingMatch?.starts_at) {
      return formatTime(bookingMatch.starts_at)
    }

    return slotId ? slotId : '시각 미지정'
  }, [bookings])

  const activeResultSummary = useMemo(() => {
    const action = selectedConversationActionResult
    if (!action) return null
    const rawStartsAt = action.payload.slot_starts_at
    const slotLabel = findSlotTime(action.payload.slot_id, rawStartsAt, action.payload.booking_id)
    const bookingLabel = action.result?.booking_id ? `예약 ${action.result.booking_id.slice(0, 8)}...` : null
    return {
      resultStatus: action.status,
      isReplacement: action.kind === 'PART_REPLACEMENT',
      part: action.payload.part === 'filter' ? '필터' : '모터',
      destination: action.payload.destination === 'demo-home' ? '데모 자택' : '데모 사무실',
      externalId: action.result?.external_id,
      assetLabel: findAssetName(action.payload.asset_id),
      bookingLabel,
      slotLabel,
      bookingStatus: action.result ? action.result.status : null,
      bookingId: action.result?.booking_id ?? action.payload.booking_id,
    }
  }, [findAssetName, findSlotTime, selectedConversationActionResult])

  const selectConversation = useCallback(async (conversationId: string) => {
    if (conversationId === selectedConversationId) return
    const epoch = bumpEpoch()

    conversationSwitchRef.current = conversationId !== selectedConversationId
    setSelectedConversationId(conversationId)
    setConversation(null)
    setMessageDraft('')
    setMessageKey('')
    setMessageFingerprint('')
    setLocalEditsAfterPending(false)
    setResolvedActionById({})

    if (!conversationId || !token || !selectedSubject) {
      return
    }

    if (typeof window !== 'undefined') {
      window.sessionStorage.setItem(buildConversationStorageKey(selectedSubject), conversationId)
    }
    setIsLoading(true)
    try {
      await loadConversation(conversationId, epoch, token, selectedSubject)
    } catch (error) {
      if (epoch === requestEpoch.current) setUiMessage(`대화 조회 실패: ${withRequestError(false, error)}`)
    } finally {
      if (epoch === requestEpoch.current) setIsLoading(false)
    }
  }, [bumpEpoch, loadConversation, selectedConversationId, selectedSubject, token])

  const updateFollowLatest = useCallback(() => {
    const container = chatScrollRef.current
    if (!container) return
    shouldFollowLatestRef.current = container.scrollHeight - container.scrollTop - container.clientHeight < 32
  }, [])

  const moveToLatestResponse = useCallback(() => {
    const container = chatScrollRef.current
    const latest = latestResponseRef.current
    if (container) {
      container.scrollTop = container.scrollHeight
    }
    latest?.scrollIntoView({ block: 'nearest', behavior: 'instant' })
    latest?.focus({ preventScroll: true })
  }, [])

  const refresh = useCallback(async () => {
    if (!selectedAccount) {
      setUiMessage(NO_ACCOUNT_TEXT)
      return
    }

    try {
      await loadBundle(selectedConversationId)
    } catch (error) {
      setUiMessage(`새로고침 실패: ${withRequestError(false, error)}`)
    }
  }, [loadBundle, selectedAccount, selectedConversationId])

  const sendMessage = useCallback(async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!canWriteMessage || !selectedConversationId) return

    const normalizedMessage = messageDraft.trim()
    if (normalizedMessage.length === 0 || normalizedMessage.length > 2000) return

    const reuseMessage = messageFingerprint === normalizedMessage && messageKey.length > 0
      ? messageKey
      : crypto.randomUUID()

    setIsSendingMessage(true)
    setLocalEditsAfterPending(true)
    setUiMessage(null)

    const epoch = bumpEpoch()

    try {
      const view = await requestJson<ConversationView>(`/api/conversations/${selectedConversationId}/messages`, token, {
        method: 'POST',
        body: JSON.stringify({
          message: normalizedMessage,
          idempotency_key: reuseMessage,
        }),
      }, { isWrite: true, timeoutMs: WRITE_TIMEOUT_MS })

      if (epoch !== requestEpoch.current) return

      setConversation(view)
      const needsReplay = view.turns.some((item) => item.user_text === normalizedMessage && item.status === 'PROCESSING')
      if (needsReplay) {
        setMessageKey(reuseMessage)
        setMessageFingerprint(normalizedMessage)
      } else {
        setMessageKey('')
        setMessageFingerprint('')
        setMessageDraft('')
      }
      setLocalEditsAfterPending(false)
      setConversations((current) => current.map((item) => (item.id === view.id ? { ...item, version: view.version, status: view.status } : item)))
      setUiMessage(needsReplay ? WRITE_UNCERTAIN_TEXT : '메시지를 전송하고 응답을 반영했습니다.')
      await loadLlmStatus(epoch).catch(() => { /* Keep the completed turn if budget refresh fails. */ })
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setMessageKey(reuseMessage)
      setMessageFingerprint(normalizedMessage)
      setUiMessage(`메시지 전송 실패: ${withRequestError(true, error)}`)
    } finally {
      if (epoch === requestEpoch.current) setIsSendingMessage(false)
    }
  }, [loadLlmStatus, canWriteMessage, messageDraft, messageFingerprint, messageKey, selectedConversationId, token, bumpEpoch])

  const confirmPendingAction = useCallback(async () => {
    if (!token || !conversation?.pending_action) return

    const action = conversation.pending_action
    setIsConfirming(true)
    setUiMessage(null)

    const epoch = bumpEpoch()
    try {
      const body: { confirmation_id?: string; payload_hash?: string } = {}
      if (action.confirmation?.id) {
        body.confirmation_id = action.confirmation.id
      }
      if (action.payload_hash) {
        body.payload_hash = action.payload_hash
      }

      const confirmed = await requestJson<PendingAction>(`/api/actions/${action.id}/confirm`, token, {
        method: 'POST',
        body: JSON.stringify(body),
      }, { isWrite: true, timeoutMs: WRITE_TIMEOUT_MS })

      if (epoch !== requestEpoch.current) return
      if (confirmed.status !== 'NEEDS_CONFIRMATION') {
        setResolvedActionById((current) => ({ ...current, [confirmed.id]: confirmed }))
        setConversation((current) => current ? {
          ...current, pending_action: null,
          turns: current.turns.map((turn) => turn.action_id === confirmed.id ? { ...turn, action: confirmed } : turn),
        } : current)
      }

      if (selectedConversationId) {
        try {
          await loadConversation(selectedConversationId, epoch, token, selectedSubject)
          await fetchBookings(epoch, token, selectedSubject)
        } catch (error) {
          if (epoch !== requestEpoch.current) return
          setUiMessage(confirmed.status === 'SUCCEEDED'
            ? '확정은 완료되었지만 대화 상태를 갱신하지 못했습니다. 새로고침해 주세요.'
            : `확정은 접수되었지만 대화 조회에 실패했습니다: ${withRequestError(false, error)}`)
          return
        }
      }
      setUiMessage(confirmed.kind === 'PART_REPLACEMENT' ? replacementStatus(confirmed.status) : '대화 예약이 확정되었습니다.')
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setUiMessage(`확정 실패: ${withRequestError(true, error)}`)
    } finally {
      if (epoch === requestEpoch.current) {
        setIsConfirming(false)
      }
    }
  }, [fetchBookings, conversation, loadConversation, selectedConversationId, selectedSubject, token, bumpEpoch])

  const handoff = useCallback(async () => {
    if (!token || !selectedConversationId) return

    const epoch = bumpEpoch()
    setIsHandoffing(true)
    setUiMessage(null)

    try {
      const view = await requestJson<ConversationView>(`/api/conversations/${selectedConversationId}/handoff`, token, {
        method: 'POST',
        body: JSON.stringify({ reason: '고객 요청으로 상담원에게 인계' }),
      }, { isWrite: true, timeoutMs: WRITE_TIMEOUT_MS })

      if (epoch !== requestEpoch.current) return
      setConversation(view)
      setConversations((current) => current.map((item) => (item.id === view.id ? { ...item, status: view.status, version: view.version } : item)))
      setUiMessage('상담원 인계 요청을 저장했습니다. 상담원이 담당 배정 후 처리합니다.')
      setLocalEditsAfterPending(false)
    } catch (error) {
      if (epoch !== requestEpoch.current) return
      setUiMessage(`인계 요청 실패: ${withRequestError(true, error)}`)
    } finally {
      if (epoch === requestEpoch.current) {
        setIsHandoffing(false)
        setIsSendingMessage(false)
      }
    }
  }, [selectedConversationId, token, bumpEpoch])

  const handleMessageChange = useCallback((value: string) => {
    setMessageDraft(value)
    if (conversation?.pending_action && value !== messageDraft) {
      setLocalEditsAfterPending(true)
    }
    if (messageFingerprint.length > 0 && value !== messageFingerprint) {
      setMessageKey('')
      setMessageFingerprint('')
    }
  }, [conversation?.pending_action, messageDraft, messageFingerprint])

  const chooseSuggestion = useCallback((suggestion: string) => {
    handleMessageChange(suggestion)
    messageInputRef.current?.focus()
  }, [handleMessageChange])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void fetchAccounts()
  }, [fetchAccounts])

  useEffect(() => {
    if (!selectedAccount) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setConversations([])
      setSelectedConversationId('')
      setConversation(null)
      setAssets([])
      setBookings([])
      setLlmStatus(null)
      setResolvedActionById({})
      return
    }

    void loadBundle()
    if (selectedSubject) {
      window.sessionStorage.setItem(ACCOUNT_SESSION_KEY, selectedSubject)
    }
  }, [loadBundle, selectedAccount, selectedSubject])

  useEffect(() => {
    if (!conversation || (!conversationSwitchRef.current && !shouldFollowLatestRef.current)) return
    const container = chatScrollRef.current
    if (container) container.scrollTop = container.scrollHeight
    conversationSwitchRef.current = false
  }, [conversation, selectedConversationId])


  return (
    <main className="shell conversation-panel">
      <header className="masthead">
        <a className="wordmark" href="#top" aria-label="ServiceFlow 상담 화면">SF</a>
        <div className="title-block" id="top">
          <p className="eyebrow">ServiceFlow 상담</p>
          <h1>대화형 상담</h1>
        </div>
        <button className="text-button" type="button" onClick={() => void refresh()} disabled={!canRefresh}>
          {isLoading ? '불러오는 중…' : '새로고침'}
        </button>
      </header>

      <section className="conversation-hero" aria-labelledby="conversation-title">
        <p className="section-label">고객 상담</p>
        <h2 id="conversation-title">무엇을 도와드릴까요?</h2>
        <p className="lede">예약 확인·변경과 부품 교체를 도와드려요. 중요한 요청은 내용을 확인하신 뒤에만 저장됩니다.</p>
      </section>

      <section className="conversation-toolbar" aria-label="대화 도구">
        {!identity && <div className="conversation-account">
          <label htmlFor="conversation-account">상담 계정</label>
          <select
            id="conversation-account"
            aria-label="대화 계정 선택"
            value={selectedAccountIndex}
            onChange={(event) => handleAccountChange(event.target.value)}
            disabled={accountsLoading || isLoading || isCreatingConversation || isHandoffing || isConfirming}
          >
            {accounts.length === 0
              ? <option value="">계정 없음</option>
              : accounts.map((account, index) => <option value={String(index)} key={account.subject}>{account.tenant_name} · {account.customer_name}</option>)}
          </select>
        </div>}
        <div className="conversation-actions">
          <button className="save-button" type="button" aria-label="새 대화" onClick={() => void createConversation()} disabled={isCreatingConversation || isLoading || isHandoffing || isConfirming || isSendingMessage || isNeedsHuman || !selectedAccount}>
            {isCreatingConversation ? '새 대화 준비 중…' : '새 대화'}
          </button>
          {conversation?.pending_action && <button className="text-button" type="button" onClick={() => {
            const title = document.getElementById('pending-title')
            title?.scrollIntoView({ block: 'center', behavior: 'instant' })
            title?.focus({ preventScroll: true })
          }}>
            확인할 내용 보기
          </button>}
        </div>
      </section>

      <div className="conversation-layout">
        <section className="chat-panel" aria-labelledby="chat-title">
          <div className="chat-heading">
            <div>
              <p className="section-label">현재 상담</p>
              <h2 id="chat-title">{selectedConversationSummary ? conversationStatusLabel(selectedConversationSummary.status) : '대화를 선택해 주세요'}</h2>
            </div>
            {conversation?.turns.length ? <button className="text-button" type="button" onClick={moveToLatestResponse}>최신 답변으로 이동</button> : null}
          </div>
          {conversation ? (
            <>
              {conversation.turns.length === 0
                ? <p className="empty-conversation">먼저 궁금한 점이나 도움이 필요한 내용을 남겨 주세요.</p>
                : (
                  <ol className="turns-list" ref={chatScrollRef} onScroll={updateFollowLatest} aria-label="대화 기록" aria-live="polite">
                    {conversation.turns.map((turn, index) => (
                      <li key={turn.id} className="turn-row">
                        <p className="user-bubble"><span>나</span>{turn.user_text || '메시지 없음'}</p>
                        <p className="assistant-bubble" ref={index === conversation.turns.length - 1 ? latestResponseRef : undefined} tabIndex={index === conversation.turns.length - 1 ? -1 : undefined}>
                          <span>ServiceFlow</span>{turn.assistant_text || (turn.status === 'PROCESSING' ? '답변을 준비하고 있어요.' : '답변을 불러오지 못했습니다.')}
                        </p>
                        {turn.status === 'PROCESSING' && <small className="turn-meta">답변을 준비하고 있어요</small>}
                        {turn.status === 'FAILED' && <small className="turn-meta">답변을 불러오지 못했습니다</small>}
                        {turn.action && turn.action.status !== 'NEEDS_CONFIRMATION' && (
                          <p className="turn-meta">처리 결과: {actionResultLabel(turn.action)}</p>
                        )}
                      </li>
                    ))}
                  </ol>
                )}

              <form className="chat-composer" onSubmit={sendMessage}>
                <label htmlFor="conversation-message">상담 메시지</label>
                <textarea
                  id="conversation-message"
                  ref={messageInputRef}
                  value={messageDraft}
                  onChange={(event) => handleMessageChange(event.target.value)}
                  placeholder="예: 내일 3시에 방문 예약이 가능한지 확인해줘"
                  maxLength={2000}
                  disabled={isComposerDisabled}
                />
                <div className="form-footer">
                  <span className={messageDraft.length > 2000 ? 'invalid' : ''}>{messageDraft.length} / 2000</span>
                  <button className="save-button" type="submit" disabled={!canWriteMessage || isSendingMessage || isNeedsHuman || isHandoffing}>
                    {isSendingMessage ? '전송 중…' : '보내기'}
                  </button>
                </div>
                <div className="suggestion-list" aria-label="메시지 예시">
                  {['이번 주 가능한 방문 시간을 알려줘', '예약을 다른 시간으로 바꾸고 싶어요', '필터 교체가 필요한 것 같아요'].map((suggestion) => (
                    <button key={suggestion} type="button" onClick={() => chooseSuggestion(suggestion)} disabled={isComposerDisabled}>{suggestion}</button>
                  ))}
                </div>
              </form>

              {conversation.pending_action && (
                <section className="confirmation-card" aria-labelledby="pending-title">
                  <div>
                    <p className="section-label">저장 전 확인</p>
                    <h2 id="pending-title" tabIndex={-1}>{conversation.pending_action.kind === 'PART_REPLACEMENT' ? '부품과 배송지를 확인해 주세요' : '예약 내용을 확인해 주세요'}</h2>
                  </div>
                  <p><strong>{actionSummary(conversation.pending_action)}</strong></p>
                  <p>제품: {findAssetName(conversation.pending_action.payload.asset_id)}</p>
                  {conversation.pending_action.kind === 'PART_REPLACEMENT' ? <>
                    <p>부품: {conversation.pending_action.payload.part === 'filter' ? '필터' : '모터'}</p>
                    <p>데모 배송지: {conversation.pending_action.payload.destination === 'demo-home' ? '데모 자택' : '데모 사무실'}</p>
                    <p>확정하면 재고를 확보하고 가짜 배송 접수 대기열에 저장합니다.</p>
                  </> : <p>방문 시간: {findSlotTime(conversation.pending_action.payload.slot_id, conversation.pending_action.payload.slot_starts_at, conversation.pending_action.payload.booking_id)} (한국 시간)</p>}
                  {conversation.pending_action.confirmation && <p className="turn-meta">{formatTime(conversation.pending_action.confirmation.expires_at)}까지 확인해 주세요.</p>}
                  <div className="confirmation-actions">
                    <button className="save-button" type="button" aria-label={conversation.pending_action.kind === 'PART_REPLACEMENT' ? '대화 교체 확정' : '대화 예약 확정'} onClick={() => void confirmPendingAction()} disabled={!canConfirmPending}>
                      {isConfirming ? '확인 내용을 저장하고 있어요…' : conversation.pending_action.kind === 'PART_REPLACEMENT' ? '교체 요청 확정' : '예약 확정'}
                    </button>
                    {localEditsAfterPending && <small className="error-copy">새 메시지를 작성해 이전 확인을 다시 검토해야 합니다.</small>}
                  </div>
                </section>
              )}

              <div className="handoff-actions">
                <button className="save-button" type="button" onClick={() => void handoff()} disabled={isHandoffing || isConfirming || isLoading || !selectedConversationId || isNeedsHuman || !token}>
                  {isHandoffing ? '인계 중…' : '상담원에게 인계'}
                </button>
              </div>
              {isNeedsHuman && (
                <p className="error-copy">인계 요청을 저장하고 AI 상담을 잠시 멈췄습니다. 상담원이 처리를 완료하면 다시 상담할 수 있습니다.</p>
              )}
            </>
          ) : selectedConversationId ? <p className="empty-conversation">대화를 불러오고 있어요.</p> : <p className="empty-conversation">오른쪽에서 이전 대화를 선택하거나 새 상담을 시작해 주세요.</p>}
        </section>

        <aside className="conversation-aside" aria-labelledby="list-title">
          <section className="conversation-history">
            <p className="section-label">이전 상담</p>
            <h2 id="list-title">최근 대화</h2>
            {conversations.length === 0 ? <p className="empty-conversation">저장된 대화가 아직 없습니다.</p> : (
              <ol className="record-list">
                {conversations.map((row) => (
                  <li key={row.id}>
                    <button className={row.id === selectedConversationId ? 'history-choice selected' : 'history-choice'} aria-pressed={row.id === selectedConversationId} type="button" onClick={() => void selectConversation(row.id)} disabled={isLoading || isCreatingConversation || isHandoffing || isConfirming || isSendingMessage}>
                      <strong>{formatTime(row.created_at)}</strong>
                      <span>{conversationStatusLabel(row.status)}</span>
                    </button>
                  </li>
                ))}
              </ol>
            )}
          </section>
          {activeResultSummary && <section className="result-card" aria-label="최근 처리 결과">
            <p className="section-label">최근 처리 결과</p>
            <h3>{activeResultSummary.isReplacement ? replacementStatus(activeResultSummary.resultStatus) : activeResultSummary.resultStatus === 'SUCCEEDED' ? actionResultLabel(selectedConversationActionResult as PendingAction) : '처리 상태를 확인하는 중입니다'}</h3>
            <p>{activeResultSummary.assetLabel}</p>
            {activeResultSummary.isReplacement ? <p>{activeResultSummary.part} · {activeResultSummary.destination}</p> : <p>{activeResultSummary.slotLabel}</p>}
            {activeResultSummary.resultStatus !== 'SUCCEEDED' && <p>새로고침하면 저장된 처리 상태를 다시 확인할 수 있어요.</p>}
          </section>}
          <details className="developer-details">
            <summary>실습 환경 정보</summary>
            <p>{llmStatus ? `${llmStatus.mode === 'fake' ? '모의 응답 모드' : '연결된 모델 모드'} · ${llmStatus.model} · ${llmStatus.reasoning}` : '상담 환경 정보를 확인하고 있어요.'}</p>
            {llmStatus && <p>호출 {llmStatus.max_calls === null ? `${llmStatus.calls}회` : `${llmStatus.calls}/${llmStatus.max_calls}회`} · 남은 예산 {formatUsd(llmStatus.remaining_usd)}</p>}
            {selectedConversationSummary && <p>대화 버전 {selectedConversationSummary.version} · 식별자 {selectedConversationSummary.id.slice(0, 8)}</p>}
            {activeResultSummary?.externalId && <p>외부 접수 식별자 {activeResultSummary.externalId}</p>}
            <p>이 화면은 공개 합성 계정과 가짜 배송 접수 흐름을 사용하는 실습 환경입니다.</p>
          </details>
        </aside>
      </div>

      <footer>
        공개 합성 계정으로만 동작하는 실습용 상담 화면입니다.
      </footer>

      {uiMessage && <p className="message" role="status" aria-live="polite">{uiMessage}</p>}
    </main>
  )
}
