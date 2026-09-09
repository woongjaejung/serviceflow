import BookingPanel from './BookingPanel'
import ConversationPanel from './ConversationPanel'
import ReplacementPanel from './ReplacementPanel'
import { type FormEvent, useCallback, useEffect, useMemo, useState } from 'react'

type LiveHealth = { status: 'alive' }
type ReadyHealth = { status: 'ready'; database: 'up' } | { status: 'not_ready'; database: 'unavailable' }
type RecordItem = { id: string; note: string; created_at: string }
type CheckState = 'checking' | 'ok' | 'error'

const architecture = [
  ['화면', '개발 기록을 입력하고 결과를 확인합니다.'],
  ['API', '입력을 검사하고 저장 요청을 받습니다.'],
  ['DB', '기록을 재시작 뒤에도 유지합니다.'],
]

function formatTime(timestamp: string) {
  const date = new Date(timestamp)
  if (Number.isNaN(date.getTime())) return timestamp
  return new Intl.DateTimeFormat('ko-KR', {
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
  return fallback || '서버에서 응답을 받지 못했습니다.'
}

export default function App() {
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
      if (!Array.isArray(result)) throw new Error('기록 목록 형식이 API 계약과 다릅니다.')
      setRecords(result as RecordItem[])
      setRecordsState('ready')
    } catch (error) {
      setRecordsState('error')
      setMessage(`기록을 불러오지 못했습니다: ${error instanceof Error ? error.message : '알 수 없는 오류'}`)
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
  const readinessText = useMemo(() => {
    if (ready === 'checking') return 'DB 상태 확인 중'
    return ready === 'ok' ? '준비됨' : 'DB 연결 확인 필요'
  }, [ready])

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
      setMessage('개발 기록을 저장했습니다. 새로고침 후에도 목록에서 확인할 수 있습니다.')
    } catch (error) {
      setMessage(`저장하지 못했습니다: ${error instanceof Error ? error.message : '알 수 없는 오류'}`)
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
    <summary>개발 연결 점검 (P0)</summary>
    <main className="shell">
      <header className="masthead">
        <a className="wordmark" href="#top" aria-label="ServiceFlow 첫 화면">SF</a>
        <div className="title-block" id="top">
          <p className="eyebrow">Independent service workflow · foundation</p>
          <h1>ServiceFlow</h1>
        </div>
        <span className="phase">P0 · 개발 기반</span>
      </header>

      <section className="intro" aria-labelledby="purpose-title">
        <p className="section-label">현재 확인하는 범위</p>
        <h2 id="purpose-title">화면에서 저장한 한 줄이<br />서버와 데이터베이스를 지나 다시 돌아오는지.</h2>
        <p className="lede">이 개발 점검 화면에서는 합성 기록의 저장과 재조회를 확인합니다. 예약과 대화 기능은 위 화면에서 사용할 수 있습니다.</p>
      </section>

      <section className="status-strip" aria-label="서비스 상태">
        <div className={`signal ${live}`}>
          <span className="signal-dot" aria-hidden="true" />
          <div><small>프로세스</small><strong>{live === 'checking' ? '확인 중' : live === 'ok' ? '실행 중' : '응답 없음'}</strong></div>
        </div>
        <div className={`signal ${ready}`}>
          <span className="signal-dot" aria-hidden="true" />
          <div><small>데이터베이스</small><strong>{readinessText}</strong></div>
        </div>
        <button className="text-button" type="button" onClick={() => void refresh()} disabled={live === 'checking' || ready === 'checking'}>상태 새로고침</button>
      </section>

      {ready === 'error' && (
        <aside className="dependency-note" aria-live="polite">
          <strong>기록 저장은 준비 상태가 된 뒤에 가능합니다.</strong>
          <span>`/health/ready`가 DB 준비 상태를 확인하지 못했습니다. API와 데이터베이스 실행 상태를 확인한 뒤 다시 시도하세요.</span>
        </aside>
      )}

      <div className="workbench">
        <section className="record-panel" aria-labelledby="record-title">
          <div className="panel-heading">
            <p className="section-label">합성 로컬 데이터</p>
            <h2 id="record-title">개발 기록</h2>
          </div>
          <form onSubmit={saveRecord}>
            <label htmlFor="note">개발 기록</label>
            <textarea id="note" value={note} onChange={(event) => setNote(event.target.value)} maxLength={500} placeholder="예: DB 재시작 뒤에도 저장된 기록을 확인했다." disabled={!isReady || isSaving} />
            <div className="form-footer">
              <span className={trimmedLength > 500 ? 'invalid' : ''}>{trimmedLength} / 500</span>
              <button className="save-button" type="submit" disabled={saveDisabled}>{isSaving ? '저장 중…' : '기록 저장'}</button>
            </div>
          </form>
          {message && <p className="message" role="status">{message}</p>}
        </section>

        <section className="records-panel" aria-labelledby="saved-title">
          <div className="panel-heading row-heading">
            <div><p className="section-label">GET /api/dev/records</p><h2 id="saved-title">저장된 기록</h2></div>
            <button className="icon-button" type="button" onClick={() => void loadRecords()} disabled={recordsState === 'loading'} aria-label="기록 목록 새로고침">↻</button>
          </div>
          {recordsState === 'loading' && <p className="state-copy">기록을 불러오는 중입니다.</p>}
          {recordsState === 'error' && <p className="state-copy error-copy">목록을 불러오지 못했습니다. 합성 인증 모드가 꺼져 있으면 개발용 경로가 비활성화됩니다.</p>}
          {recordsState === 'ready' && records.length === 0 && <p className="state-copy">아직 저장한 기록이 없습니다. 위에서 첫 개발 기록을 남겨보세요.</p>}
          {recordsState === 'ready' && records.length > 0 && (
            <ol className="record-list">
              {records.map((record) => <li key={record.id}><p>{record.note}</p><time dateTime={record.created_at}>{formatTime(record.created_at)}</time></li>)}
            </ol>
          )}
        </section>
      </div>

      <section className="architecture" aria-labelledby="architecture-title">
        <div><p className="section-label">P0 데이터 흐름</p><h2 id="architecture-title">작은 기록으로 확인하는 세 단계</h2></div>
        <ol className="flow-list">
          {architecture.map(([name, description], index) => <li key={name}><span>{String(index + 1).padStart(2, '0')}</span><div><strong>{name}</strong><p>{description}</p></div></li>)}
        </ol>
      </section>

      <footer>ServiceFlow P0 · 합성 데이터 전용 · 운영 기능 아님</footer>
    </main>
    </details>
    </>
  )
}
