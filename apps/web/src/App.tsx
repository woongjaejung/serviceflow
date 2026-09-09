import { t, useLocale, localizeMessage, dateLocale } from './i18n'
import BookingPanel from './BookingPanel'
import ConversationPanel from './ConversationPanel'
import ReplacementPanel from './ReplacementPanel'
import { type FormEvent, useCallback, useEffect, useState } from 'react'

type LiveHealth = { status: 'alive' }
type ReadyHealth = { status: 'ready'; database: 'up' } | { status: 'not_ready'; database: 'unavailable' }
type RecordItem = { id: string; note: string; created_at: string }
type CheckState = 'checking' | 'ok' | 'error'



function formatTime(timestamp: string) {
  const date = new Date(timestamp)
  if (Number.isNaN(date.getTime())) return timestamp
  return new Intl.DateTimeFormat(dateLocale(), {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: 'Asia/Seoul',
  }).format(date)
}

function isLiveHealth(value: unknown): value is LiveHealth {
  return typeof value === 'object' && value !== null && 'status' in value && value.status === 'alive'
}

function isReadyHealth(value: unknown): value is ReadyHealth {
  if (typeof value !== 'object' || value === null || !('status' in value) || !('database' in value)) return false
  return (value.status === 'ready' && value.database === 'up') || (value.status === 'not_ready' && value.database === 'unavailable')
}

async function checkLive() {
  const response = await fetch('/health/live', { signal: AbortSignal.timeout(5000) })
  return response.ok && isLiveHealth(await response.json())
}

async function checkReady() {
  const response = await fetch('/health/ready', { signal: AbortSignal.timeout(5000) })
  if (!response.ok) return false
  const health = await response.json()
  return isReadyHealth(health) && health.status === 'ready' && health.database === 'up'
}

async function readError(response: Response) {
  const fallback = `${response.status} ${response.statusText}`.trim()
  try {
    const body: unknown = await response.json()
    if (typeof body === 'object' && body !== null && 'detail' in body && typeof body.detail === 'string') {
      return body.detail
    }
  } catch {
    // Some proxy and server errors have no JSON body.
  }
  return fallback || t("서버에서 응답을 받지 못했습니다.", "No response from the server.")
}

export default function App() {
  useLocale()
  const architecture = [
    [t("화면", "Interface"), t("개발 기록을 입력하고 결과를 확인합니다.", "Enter a development note and see the result.")],
    ['API', t("입력을 검사하고 저장 요청을 받습니다.", "Validate the input and accept a save request.")],
    ['DB', t("기록을 재시작 뒤에도 유지합니다.", "Keep records available after a restart.")],
  ]
  const [live, setLive] = useState<CheckState>('checking')
  const [ready, setReady] = useState<CheckState>('checking')
  const [records, setRecords] = useState<RecordItem[]>([])
  const [note, setNote] = useState('')
  const [recordsState, setRecordsState] = useState<'loading' | 'ready' | 'error'>('loading')
  const [isSaving, setIsSaving] = useState(false)
  const [message, setMessage] = useState<string | null>(null)

  const loadHealth = useCallback(async () => {
    setLive('checking')
    setReady('checking')
    const [liveResult, readyResult] = await Promise.allSettled([
      checkLive(),
      checkReady(),
    ])

    setLive(liveResult.status === 'fulfilled' && liveResult.value ? 'ok' : 'error')
    setReady(readyResult.status === 'fulfilled' && readyResult.value ? 'ok' : 'error')
  }, [])

  const loadRecords = useCallback(async () => {
    setRecordsState('loading')
    try {
      const response = await fetch('/api/dev/records')
      if (!response.ok) throw new Error(await readError(response))
      const result: unknown = await response.json()
      if (!Array.isArray(result)) throw new Error(t("기록 목록 형식이 API 계약과 다릅니다.", "The record list does not match the API contract."))
      setRecords(result as RecordItem[])
      setRecordsState('ready')
    } catch (error) {
      setRecordsState('error')
      setMessage(t(`기록을 불러오지 못했습니다: ${error instanceof Error ? error.message : "알 수 없는 오류"}`, `Could not load records: ${error instanceof Error ? error.message : "Unknown error"}`))
    }
  }, [])

  const refresh = useCallback(async () => {
    setMessage(null)
    await Promise.all([loadHealth(), loadRecords()])
  }, [loadHealth, loadRecords])

  useEffect(() => {
    const timer = window.setTimeout(() => { void refresh() }, 0)
    return () => window.clearTimeout(timer)
  }, [refresh])

  const isReady = ready === 'ok'
  const trimmedLength = note.trim().length
  const saveDisabled = !isReady || isSaving || trimmedLength === 0 || trimmedLength > 500
  const readinessText = (() => {
    if (ready === 'checking') return t("DB 상태 확인 중", "Checking database")
    return ready === 'ok' ? t("준비됨", "Ready") : t("DB 연결 확인 필요", "Check database connection")
  })()

  async function saveRecord(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saveDisabled) return

    setIsSaving(true)
    setMessage(null)
    try {
      const response = await fetch('/api/dev/records', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ note: note.trim() }),
      })
      if (!response.ok) throw new Error(await readError(response))
      const saved = (await response.json()) as RecordItem
      setRecords((current) => [saved, ...current.filter((record) => record.id !== saved.id)])
      setRecordsState('ready')
      setNote('')
      setMessage(t("개발 기록을 저장했습니다. 새로고침 후에도 목록에서 확인할 수 있습니다.", "Development note saved. It will remain available after refreshing."))
    } catch (error) {
      setMessage(t(`저장하지 못했습니다: ${error instanceof Error ? error.message : "알 수 없는 오류"}`, `Could not save: ${error instanceof Error ? error.message : "Unknown error"}`))
    } finally {
      setIsSaving(false)
    }
  }

  return (
    <>
    <ConversationPanel />
    <ReplacementPanel />
    <BookingPanel />
    <details className="p0-details">
    <summary>{t("개발 연결 점검 (P0)", "Development connection check (P0)")}</summary>
    <main className="shell">
      <header className="masthead">
        <a className="wordmark" href="#top" aria-label={t("ServiceFlow 첫 화면", "ServiceFlow home")}>SF</a>
        <div className="title-block" id="top">
          <p className="eyebrow">Independent service workflow · foundation</p>
          <h1>ServiceFlow</h1>
        </div>
        <span className="phase">{t("P0 · 개발 기반", "P0 · Foundation")}</span>
      </header>

      <section className="intro" aria-labelledby="purpose-title">
        <p className="section-label">{t("현재 확인하는 범위", "What this checks")}</p>
        <h2 id="purpose-title">{t("화면에서 저장한 한 줄이", "A note saved in the interface")}<br />{t("서버와 데이터베이스를 지나 다시 돌아오는지.", "travels through the server and database and comes back.")}</h2>
        <p className="lede">{t("이 개발 점검 화면에서는 합성 기록의 저장과 재조회를 확인합니다. 예약과 대화 기능은 위 화면에서 사용할 수 있습니다.", "This development screen verifies saving and retrieving synthetic records. Use the panels above for bookings and conversations.")}</p>
      </section>

      <section className="status-strip" aria-label={t("서비스 상태", "Service status")}>
        <div className={`signal ${live}`}>
          <span className="signal-dot" aria-hidden="true" />
          <div><small>{t("프로세스", "Process")}</small><strong>{live === 'checking' ? t("확인 중", "Checking") : live === 'ok' ? t("실행 중", "Running") : t("응답 없음", "No response")}</strong></div>
        </div>
        <div className={`signal ${ready}`}>
          <span className="signal-dot" aria-hidden="true" />
          <div><small>{t("데이터베이스", "Database")}</small><strong>{readinessText}</strong></div>
        </div>
        <button className="text-button" type="button" onClick={() => void refresh()} disabled={live === 'checking' || ready === 'checking'}>{t("상태 새로고침", "Refresh status")}</button>
      </section>

      {ready === 'error' && (
        <aside className="dependency-note" aria-live="polite">
          <strong>{t("기록 저장은 준비 상태가 된 뒤에 가능합니다.", "Saving becomes available when the database is ready.")}</strong>
          <span>{t("`/health/ready`가 DB 준비 상태를 확인하지 못했습니다. API와 데이터베이스 실행 상태를 확인한 뒤 다시 시도하세요.", "The readiness check could not confirm database availability. Check the API and database, then try again.")}</span>
        </aside>
      )}

      <div className="workbench">
        <section className="record-panel" aria-labelledby="record-title">
          <div className="panel-heading">
            <p className="section-label">{t("합성 로컬 데이터", "Synthetic local data")}</p>
            <h2 id="record-title">{t("개발 기록", "Development notes")}</h2>
          </div>
          <form onSubmit={saveRecord}>
            <label htmlFor="note">{t("개발 기록", "Development notes")}</label>
            <textarea id="note" value={note} onChange={(event) => setNote(event.target.value)} maxLength={500} placeholder={t("예: DB 재시작 뒤에도 저장된 기록을 확인했다.", "Example: The saved record was still available after restarting the database.")} disabled={!isReady || isSaving} />
            <div className="form-footer">
              <span className={trimmedLength > 500 ? 'invalid' : ''}>{trimmedLength} / 500</span>
              <button className="save-button" type="submit" disabled={saveDisabled}>{isSaving ? t("저장 중…", "Saving…") : t("기록 저장", "Save note")}</button>
            </div>
          </form>
          {message && <p className="message" role="status">{localizeMessage(message)}</p>}
        </section>

        <section className="records-panel" aria-labelledby="saved-title">
          <div className="panel-heading row-heading">
            <div><p className="section-label">GET /api/dev/records</p><h2 id="saved-title">{t("저장된 기록", "Saved records")}</h2></div>
            <button className="icon-button" type="button" onClick={() => void loadRecords()} disabled={recordsState === 'loading'} aria-label={t("기록 목록 새로고침", "Refresh records")}>↻</button>
          </div>
          {recordsState === 'loading' && <p className="state-copy">{t("기록을 불러오는 중입니다.", "Loading records.")}</p>}
          {recordsState === 'error' && <p className="state-copy error-copy">{t("목록을 불러오지 못했습니다. 합성 인증 모드가 꺼져 있으면 개발용 경로가 비활성화됩니다.", "Could not load records. Development endpoints are disabled when synthetic authentication is off.")}</p>}
          {recordsState === 'ready' && records.length === 0 && <p className="state-copy">{t("아직 저장한 기록이 없습니다. 위에서 첫 개발 기록을 남겨보세요.", "No saved records yet. Add your first development note above.")}</p>}
          {recordsState === 'ready' && records.length > 0 && (
            <ol className="record-list">
              {records.map((record) => <li key={record.id}><p>{record.note}</p><time dateTime={record.created_at}>{formatTime(record.created_at)}</time></li>)}
            </ol>
          )}
        </section>
      </div>

      <section className="architecture" aria-labelledby="architecture-title">
        <div><p className="section-label">{t("P0 데이터 흐름", "P0 data flow")}</p><h2 id="architecture-title">{t("작은 기록으로 확인하는 세 단계", "Three steps, one small record")}</h2></div>
        <ol className="flow-list">
          {architecture.map(([name, description], index) => <li key={name}><span>{String(index + 1).padStart(2, '0')}</span><div><strong>{name}</strong><p>{description}</p></div></li>)}
        </ol>
      </section>

      <footer>{t("ServiceFlow P0 · 합성 데이터 전용 · 운영 기능 아님", "ServiceFlow P0 · Synthetic data only · Development check")}</footer>
    </main>
    </details>
    </>
  )
}
