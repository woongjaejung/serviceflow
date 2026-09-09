import { apiFetch, type CustomerIdentity } from './session'
import { localizeMessage, t, useLocale } from './i18n'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

type DemoAccount = { subject: string; token: string; tenant_id: string; customer_id: string; customer_name: string; tenant_name: string }
type Asset = { id: string; name: string; purchased_at: string; version: number }
type Inventory = { part: Part; available: number; reserved: number }
type Part = 'filter' | 'motor'
type Destination = 'demo-home' | 'demo-office'
type ReplacementStatus = 'NEEDS_CONFIRMATION' | 'QUEUED' | 'EXECUTING' | 'UNKNOWN_EXTERNAL_RESULT' | 'SUCCEEDED' | 'FAILED' | 'NEEDS_HUMAN'
type Confirmation = { id: string; expires_at: string; consumed_at: string | null }
type Action = {
  id: string
  kind: 'PART_REPLACEMENT'
  status: ReplacementStatus
  payload: { asset_id: string; part: Part; destination: Destination }
  payload_hash: string
  confirmation: Confirmation | null
  result: { replacement_id: string; part: string; destination: string | null; status: ReplacementStatus; external_id: string | null } | null
}
type Replacement = { id: string; action_id: string | null; asset_id: string; asset_name: string; part: string; destination: string | null; status: Exclude<ReplacementStatus, 'NEEDS_CONFIRMATION'>; confirmed_at: string | null; external_id: string | null; attempts: number | null; last_error: string | null }
type ApiDetail = { detail?: { message?: string; code?: string } | string }

const ACCOUNT_SESSION_KEY = 's3_replacement_selected_subject'
const UNKNOWN_RESULT_TEXT = '외부 시스템의 최종 결과를 아직 확인하지 못했습니다. 재고는 계속 예약 상태로 유지됩니다.'
function writeUncertainText() { return t('처리 결과를 아직 확인하지 못했습니다. 같은 제안 또는 확인 요청을 다시 보내면 중복 없이 저장된 상태를 확인합니다.', 'The request result is not confirmed yet. Retry the same proposal or confirmation to retrieve the saved state without duplication.') }

function errorMessage(error: unknown, write = false) {
  if (error instanceof Error) return error.message
  return write ? t('처리 결과를 확인하지 못했습니다. 같은 확인 요청을 다시 보내면 저장된 상태를 다시 확인합니다.', 'The request result could not be confirmed. Retry the same confirmation to check the saved state.') : t('요청을 보내지 못했습니다.', 'The request could not be sent.')
}

async function requestJson<T>(url: string, token?: string, init?: RequestInit, isWrite = false): Promise<T> {
  const headers = new Headers(init?.headers)
  if (token) headers.set('Authorization', `Bearer ${token}`)
  if (init?.body) headers.set('Content-Type', 'application/json')
  let response: Response
  try {
    response = await apiFetch(url, { ...init, headers })
  } catch {
    throw new Error(isWrite ? writeUncertainText() : t('요청을 보내지 못했습니다. 네트워크 연결을 확인해 주세요.', 'The request could not be sent. Check your network connection.'))
  }
  if (!response.ok) {
    let detail: ApiDetail | undefined
    try { detail = await response.json() as ApiDetail } catch { /* response text is not a safe customer message */ }
    const text = typeof detail?.detail === 'string'
      ? detail.detail
      : detail?.detail?.message ?? detail?.detail?.code ?? `${response.status} ${response.statusText}`
    throw new Error(text)
  }
  try {
    return await response.json() as T
  } catch {
    throw new Error(isWrite ? writeUncertainText() : t('응답 형식을 읽지 못했습니다.', 'The response format could not be read.'))
  }
}

function statusLabel(status: ReplacementStatus) {
  const labels: Record<ReplacementStatus, string> = {
    NEEDS_CONFIRMATION: t('고객 확인 대기', 'Awaiting customer confirmation'),
    QUEUED: t('접수 대기', 'Request queued'), EXECUTING: t('접수 진행 중', 'Request in progress'),
    UNKNOWN_EXTERNAL_RESULT: t('접수 결과 확인 중', 'Checking request result'), SUCCEEDED: t('모의 배송 접수 완료', 'Demo delivery request completed'),
    FAILED: t('접수 거절', 'Request rejected'), NEEDS_HUMAN: t('담당자 확인 필요', 'Staff review needed'),
  }
  return labels[status]
}

function partLabel(part: string) { return part === 'filter' ? t('필터', 'Filter') : part === 'motor' ? t('모터', 'Motor') : part || t('부품 정보 없음', 'No part information') }
function destinationLabel(destination: string | null) { return destination === 'demo-home' ? t('데모 자택', 'Demo home') : destination === 'demo-office' ? t('데모 사무실', 'Demo office') : t('배송 정보 없음', 'No delivery information') }

export default function ReplacementPanel({ identity }: { identity?: CustomerIdentity }) {
  useLocale()
  const [accounts, setAccounts] = useState<DemoAccount[]>([])
  const [selectedAccountIndex, setSelectedAccountIndex] = useState('')
  const selectedAccount = useMemo(() => accounts[Number(selectedAccountIndex)] ?? null, [accounts, selectedAccountIndex])
  const [assets, setAssets] = useState<Asset[]>([])
  const [inventory, setInventory] = useState<Inventory[]>([])
  const [replacements, setReplacements] = useState<Replacement[]>([])
  const [assetId, setAssetId] = useState('')
  const [part, setPart] = useState<Part>('filter')
  const [destination, setDestination] = useState<Destination>('demo-home')
  const [action, setAction] = useState<Action | null>(null)
  const [loading, setLoading] = useState(false)
  const [proposing, setProposing] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const epoch = useRef(0)
  const proposalKey = useRef<string | null>(null)

  const invalidateDraft = useCallback(() => {
    proposalKey.current = null
    setAction(null)
  }, [])

  const refresh = useCallback(async (requestEpoch = epoch.current, account = selectedAccount) => {
    if (!account) return
    setLoading(true)
    try {
      const [nextAssets, nextInventory, nextReplacements] = await Promise.all([
        requestJson<Asset[]>('/api/assets', account.token),
        requestJson<Inventory[]>('/api/inventory', account.token),
        requestJson<Replacement[]>('/api/replacements', account.token),
      ])
      if (requestEpoch !== epoch.current) return
      setAssets(nextAssets)
      setInventory(nextInventory)
      setReplacements(nextReplacements)
      setAction((current) => {
        if (!current || current.status === 'NEEDS_CONFIRMATION') return current
        const replacement = nextReplacements.find((item) => item.action_id === current.id)
        if (!replacement) return current
        return {
          ...current,
          status: replacement.status,
          result: {
            replacement_id: replacement.id,
            part: replacement.part,
            destination: replacement.destination,
            status: replacement.status,
            external_id: replacement.external_id,
          },
        }
      })
      setAssetId((current) => nextAssets.some((asset) => asset.id === current) ? current : nextAssets[0]?.id ?? '')
    } catch (error) {
      if (requestEpoch === epoch.current) setMessage(t(`상태를 불러오지 못했습니다: ${errorMessage(error)}`, `Could not load status: ${errorMessage(error)}`))
    } finally {
      if (requestEpoch === epoch.current) setLoading(false)
    }
  }, [selectedAccount])

  useEffect(() => {
    let cancelled = false
    void (identity ? Promise.resolve([identity]) : requestJson<DemoAccount[]>('/api/demo/accounts')).then((nextAccounts) => {
      if (cancelled) return
      setAccounts(nextAccounts)
      const remembered = window.sessionStorage.getItem(ACCOUNT_SESSION_KEY)
      const nextIndex = nextAccounts.findIndex((account) => account.subject === remembered)
      setSelectedAccountIndex(String(nextIndex >= 0 ? nextIndex : 0))
    }).catch((error) => {
      if (!cancelled) setMessage(t(`계정 목록을 불러오지 못했습니다: ${errorMessage(error)}`, `Could not load the account list: ${errorMessage(error)}`))
    })
    return () => { cancelled = true }
  }, [identity])

  useEffect(() => {
    if (!selectedAccount) return
    const requestEpoch = ++epoch.current
    window.sessionStorage.setItem(ACCOUNT_SESSION_KEY, selectedAccount.subject)
    void refresh(requestEpoch, selectedAccount)
  }, [refresh, selectedAccount])

  const handleAccountChange = (value: string) => {
    if (value === selectedAccountIndex) return
    epoch.current += 1
    invalidateDraft()
    setAssets([])
    setInventory([])
    setReplacements([])
    setAssetId('')
    setMessage(null)
    setSelectedAccountIndex(value)
  }

  const handlePropose = async () => {
    if (!selectedAccount || !assetId) return
    const requestEpoch = epoch.current
    setProposing(true)
    setMessage(null)
    proposalKey.current ??= crypto.randomUUID()
    try {
      const nextAction = await requestJson<Action>('/api/replacements', selectedAccount.token, {
        method: 'POST',
        body: JSON.stringify({ asset_id: assetId, part, destination, idempotency_key: proposalKey.current }),
      }, true)
      if (requestEpoch !== epoch.current) return
      setAction(nextAction)
      setMessage(t('선택한 제품·부품·장소를 확인한 뒤 확정해 주세요.', 'Review the selected product, part, and location before confirming.'))
    } catch (error) {
      if (requestEpoch === epoch.current) setMessage(errorMessage(error, true))
    } finally {
      if (requestEpoch === epoch.current) setProposing(false)
    }
  }

  const handleConfirm = async () => {
    if (!selectedAccount || !action?.confirmation) return
    const requestEpoch = epoch.current
    setConfirming(true)
    setMessage(null)
    try {
      const confirmed = await requestJson<Action>(`/api/actions/${action.id}/confirm`, selectedAccount.token, {
        method: 'POST',
        body: JSON.stringify({ confirmation_id: action.confirmation.id, payload_hash: action.payload_hash }),
      }, true)
      if (requestEpoch !== epoch.current) return
      setAction(confirmed)
      await refresh(requestEpoch, selectedAccount)
      if (confirmed.status === 'QUEUED') setMessage(t('교체 요청이 접수 대기열에 저장되었습니다. 완료된 교체가 아닙니다.', 'The replacement request was saved in the queue. It is not completed yet.'))
    } catch (error) {
      if (requestEpoch === epoch.current) setMessage(errorMessage(error, true))
    } finally {
      if (requestEpoch === epoch.current) setConfirming(false)
    }
  }

  const currentAsset = assets.find((asset) => asset.id === assetId)
  const canConfirm = action?.status === 'NEEDS_CONFIRMATION' && action.confirmation !== null
  const busy = loading || proposing || confirming
  const actionStatusCopy = action?.status === 'NEEDS_CONFIRMATION'
    ? t('내용이 맞으면 고객이 직접 확정합니다.', 'The customer confirms when the details are correct.')
    : action?.status === 'QUEUED'
      ? t('완료된 교체가 아닙니다. 외부 접수 대기열에서 처리될 예정입니다.', 'This replacement is not complete. It will be handled in the external request queue.')
      : action?.status === 'EXECUTING'
        ? t('외부 접수 결과를 확인하고 있습니다.', 'Checking the external request result.')
        : action?.status === 'UNKNOWN_EXTERNAL_RESULT'
          ? UNKNOWN_RESULT_TEXT
          : action?.status === 'SUCCEEDED'
            ? t('외부 접수가 완료되었습니다.', 'The external request was completed.')
            : action?.status === 'FAILED'
              ? t('외부 접수가 명확히 거절되었습니다. 최신 재고 상태를 확인해 주세요.', 'The external request was rejected. Check the latest inventory status.')
              : action?.status === 'NEEDS_HUMAN'
                ? t('자동 확인 횟수를 모두 사용했습니다. 담당자 확인이 필요합니다.', 'All automatic checks have been used. Staff review is needed.')
                : null

  return (
    <main className="shell booking-panel replacement-panel">
      <header className="masthead">
        <a className="wordmark" href="#replacement-top" aria-label={t('ServiceFlow 부품 교체 화면', 'ServiceFlow part replacement')}>SF</a>
        <div className="title-block" id="replacement-top"><p className="eyebrow">{t('부품 관리', 'PARTS & CARE')}</p><h1>{t('부품 교체', 'Part replacement')}</h1></div>
        <span className="phase">{t('부품 접수 관리', 'Part request management')}</span>
      </header>
      <section className="intro"><p className="section-label">{t('오래 쓰는 즐거움', 'Care that lasts')}</p><h2>{t('필요한 부품을 찾고,', 'Find the part you need,')}<br />{t('교체 접수를 확인하세요.', 'then review the replacement request.')}</h2><p className="lede">{t('제품과 부품, 배송 장소를 선택해 주세요. 내용을 확정하면 접수가 시작됩니다. 데모 환경으로 실제 배송은 이루어지지 않습니다.', 'Choose a product, part, and delivery address. The request starts after confirmation. No real delivery occurs in this demo environment.')}</p></section>
      <section className="status-strip">
        <div className={`signal ${selectedAccount ? 'ok' : ''}`}><span className="signal-dot" aria-hidden="true" /><div><small>{t('교체 계정', 'Replacement account')}</small><strong>{selectedAccount ? selectedAccount.customer_name : t('선택 필요', 'Selection required')}</strong></div></div>
        <div className="signal"><span className="signal-dot" aria-hidden="true" /><div><small>{t('교체 기록', 'Replacement records')}</small><strong>{loading ? t('갱신 중', 'Refreshing') : `${replacements.length}${t('건', '')}`}</strong></div></div>
        <button className="text-button" type="button" onClick={() => void refresh()} disabled={!selectedAccount || busy}>{t('교체 상태 새로고침', 'Refresh replacement status')}</button>
      </section>
      <div className="workbench">
        <section className="record-panel" aria-labelledby="replacement-form-title">
          <div className="panel-heading"><p className="section-label">{t('교체 요청', 'REPLACEMENT REQUEST')}</p><h2 id="replacement-form-title">{t('부품 교체 신청', 'Request part replacement')}</h2></div>
          {!identity && <>
          <label htmlFor="replacement-account">{t('실습 계정', 'Practice account')}</label>
          <select id="replacement-account" aria-label={t('교체용 합성 계정 선택', 'Select synthetic replacement account')} value={selectedAccountIndex} onChange={(event) => handleAccountChange(event.target.value)} disabled={!!identity || proposing || confirming}>
            {accounts.length === 0 ? <option value="">{t('계정 없음', 'No accounts')}</option> : accounts.map((account, index) => <option value={String(index)} key={account.subject}>{account.tenant_name} / {account.customer_name}</option>)}
          </select>
          </>}
          <label htmlFor="replacement-asset">{t('제품', 'Product')}</label>
          <select id="replacement-asset" aria-label={t('교체 제품', 'Replacement product')} value={assetId} onChange={(event) => { setAssetId(event.target.value); invalidateDraft() }} disabled={!selectedAccount || busy || assets.length === 0}>
            {assets.length === 0 ? <option value="">{t('제품 없음', 'No products')}</option> : assets.map((asset) => <option value={asset.id} key={asset.id}>{asset.name}</option>)}
          </select>
          <label htmlFor="replacement-part">{t('부품', 'Part')}</label>
          <select id="replacement-part" aria-label={t('교체 부품', 'Replacement part')} value={part} onChange={(event) => { setPart(event.target.value as Part); invalidateDraft() }} disabled={!selectedAccount || busy}>
            <option value="filter">{t('필터', 'Filter')}</option><option value="motor">{t('모터', 'Motor')}</option>
          </select>
          <label htmlFor="replacement-destination">{t('배송 장소', 'Delivery address')}</label>
          <select id="replacement-destination" aria-label={t('교체 배송 장소', 'Replacement delivery address')} value={destination} onChange={(event) => { setDestination(event.target.value as Destination); invalidateDraft() }} disabled={!selectedAccount || busy}>
            <option value="demo-home">{t('데모 자택', 'Demo home')}</option><option value="demo-office">{t('데모 사무실', 'Demo office')}</option>
          </select>
          <div className="form-footer"><span className={!assetId ? 'invalid' : ''}>{currentAsset ? `${currentAsset.name} / ${partLabel(part)} / ${destinationLabel(destination)}` : t('제품 선택 필요', 'Product selection required')}</span><button className="save-button" type="button" onClick={() => void handlePropose()} disabled={!selectedAccount || !assetId || busy}>{proposing ? t('제안 생성 중…', 'Creating proposal…') : t('교체 제안 만들기', 'Create replacement proposal')}</button></div>
          {message && <p className="message" role="status">{localizeMessage(message)}</p>}
        </section>
        <section className="records-panel" aria-labelledby="inventory-title">
          <div className="panel-heading"><p className="section-label">{t('현재 부품 현황', 'Current part inventory')}</p><h2 id="inventory-title">{t('사용 가능한 부품', 'Available parts')}</h2></div>
          <ul className="record-list" aria-label={t('부품 재고 목록', 'Part inventory list')}>{inventory.map((row) => <li key={row.part}><p>{partLabel(row.part)}: {t('사용 가능', 'Available')} {row.available}{t('개', '')}</p><small>{t('예약 재고', 'Reserved inventory')} {row.reserved}{t('개', '')}</small></li>)}</ul>
        </section>
      </div>
      {action && <section className="architecture" aria-labelledby="replacement-confirm-title"><div><p className="section-label">{t('신청 전 확인', 'Review before request')}</p><h2 id="replacement-confirm-title">{t('교체 내용 확인', 'Review replacement details')}</h2></div><div className="flow-list"><ul><li><strong>{statusLabel(action.status)}</strong><p>{t('제품', 'Product')} {assets.find((asset) => asset.id === action.payload.asset_id)?.name ?? action.payload.asset_id} / {t('부품', 'Part')} {partLabel(action.payload.part)} / {t('장소', 'Location')} {destinationLabel(action.payload.destination)}</p><p>{actionStatusCopy}</p>{action.result?.external_id && <p>{t('외부 접수 번호:', 'External request number:')} {action.result.external_id}</p>}{canConfirm && <button className="save-button" type="button" onClick={() => void handleConfirm()} disabled={confirming}>{confirming ? t('확정 중…', 'Confirming…') : t('교체 확정', 'Confirm replacement')}</button>}</li></ul></div></section>}
      <section className="records-panel" aria-labelledby="replacement-list-title"><div className="panel-heading row-heading"><div><p className="section-label">{t('저장된 교체', 'Saved replacements')}</p><h2 id="replacement-list-title">{t('교체 상태 목록', 'Replacement status list')}</h2></div></div>{replacements.length === 0 ? <p className="state-copy">{t('아직 확정된 교체 요청이 없습니다.', 'There are no confirmed replacement requests yet.')}</p> : <ul className="record-list" aria-label={t('교체 상태 목록', 'Replacement status list')}>{replacements.map((replacement) => <li key={replacement.id}><p>{replacement.asset_name} / {partLabel(replacement.part)} / {destinationLabel(replacement.destination)}</p><small>{statusLabel(replacement.status)} · {t('예약 재고 유지 여부는 위 재고에서 확인하세요.', 'Check reserved inventory above.')}</small>{replacement.external_id && <small>{t('외부 접수 번호:', 'External request number:')} {replacement.external_id}</small>}{replacement.status === 'UNKNOWN_EXTERNAL_RESULT' && <small>{t(UNKNOWN_RESULT_TEXT, 'The final result from the external system is not available yet. Inventory remains reserved.')}</small>}{replacement.last_error && <small>{t('최근 확인:', 'Latest check:')} {replacement.last_error}</small>}</li>)}</ul>}</section>
    </main>
  )
}
