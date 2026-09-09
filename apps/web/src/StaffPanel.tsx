import { useCallback, useEffect, useRef, useState } from 'react'
import { apiFetch } from './session'

type Case = { id: string; customer_id: string; customer_name: string; status: 'OPEN' | 'ASSIGNED' | 'RESOLVED'; assigned_to: string | null; version: number; customer_statement: string; created_at: string }
type Detail = Case & { server_facts: { bookings: { id: string; status: string; asset_name?: string; starts_at?: string }[]; replacements: { id: string; status: string; part: string; external_id: string | null }[] }; events: { id: string; event: string; note: string | null; created_at: string; actor_id: string | null }[] }
const statusText = { OPEN: '배정 대기', ASSIGNED: '상담 중', RESOLVED: '처리 완료' }
async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(url, init)
  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: { message?: string } } | null
    throw new Error(body?.detail?.message ?? '요청 결과를 확인하지 못했습니다. 목록을 새로고침해 주세요.')
  }
  return response.json() as Promise<T>
}

export default function StaffPanel({ principalId }: { principalId: string }) {
  const [cases, setCases] = useState<Case[]>([])
  const [detail, setDetail] = useState<Detail | null>(null)
  const [note, setNote] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const epoch = useRef(0)
  const refresh = useCallback(async () => {
    setBusy(true)
    try { setCases(await request<Case[]>('/api/staff/handoffs')) }
    catch (error) { setMessage(error instanceof Error ? error.message : '목록 조회 실패') }
    finally { setBusy(false) }
  }, [])
  useEffect(() => { const timer = window.setTimeout(() => { void refresh() }, 0); return () => window.clearTimeout(timer) }, [refresh])
  async function selectCase(id: string) {
    const ticket = ++epoch.current
    setBusy(true); setMessage(''); setDetail(null); setNote('')
    try { const next = await request<Detail>(`/api/staff/handoffs/${id}`); if (ticket === epoch.current) setDetail(next) }
    catch { if (ticket === epoch.current) setMessage('상담 내용을 불러오지 못했습니다.') }
    finally { if (ticket === epoch.current) setBusy(false) }
  }
  async function act(action: 'claim' | 'resolve') {
    if (!detail) return
    setBusy(true); setMessage('')
    try {
      await request(`/api/staff/handoffs/${detail.id}/${action}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ version: detail.version, ...(action === 'resolve' ? { note: note.trim() } : {}) }) })
      setDetail(await request<Detail>(`/api/staff/handoffs/${detail.id}`))
      setCases(await request<Case[]>('/api/staff/handoffs'))
      setMessage(action === 'claim' ? '담당자로 배정되었습니다.' : '처리 기록을 저장하고 고객의 AI 상담을 재개했습니다.')
      setNote('')
    } catch (error) { setMessage(error instanceof Error ? error.message : '저장 결과 확인 실패') }
    finally { setBusy(false) }
  }
  return <main className="shell staff-panel">
    <header className="masthead"><span className="wordmark">SF</span><h1>상담원 업무</h1><span className="phase">인계 관리</span></header>
    <section className="intro"><p className="section-label">사람의 확인이 필요한 요청</p><h2>인계받고, 확인하고,<br />상담을 마무리하세요.</h2><p className="lede">고객이 전한 내용과 서버에 저장된 업무 사실을 함께 확인합니다.</p></section>
    <button className="text-button" disabled={busy} onClick={() => { setDetail(null); void refresh() }}>인계 목록 새로고침</button>
    {message && <p className="message" role="status">{message}</p>}
    <div className="workbench staff-layout">
      <section className="record-panel"><h2>인계 목록</h2>{cases.length === 0 && <p>표시할 인계 요청이 없습니다.</p>}<ul className="record-list">{cases.map((item) => <li key={item.id}><button className="text-button" disabled={busy} onClick={() => void selectCase(item.id)}>{item.customer_name} · {statusText[item.status]}</button><p>{item.customer_statement}</p></li>)}</ul></section>
      <section className="records-panel" aria-label="인계 상세">{!detail ? <p>확인할 요청을 선택하세요.</p> : <>
        <h2>{detail.customer_name}</h2><p><strong>{statusText[detail.status]}</strong> · {detail.assigned_to === principalId ? '내 담당' : detail.assigned_to ? '다른 상담원 담당' : '담당자 없음'}</p>
        <h3>고객이 전한 내용</h3><p>{detail.customer_statement}</p>
        <h3>서버에서 확인한 사실</h3><ul className="record-list">{detail.server_facts.bookings.map((row) => <li key={row.id}>예약: {row.asset_name ?? row.id} · {row.status}{row.starts_at && ` · ${row.starts_at}`}</li>)}{detail.server_facts.replacements.map((row) => <li key={row.id}>교체: {row.part} · {row.status} · {row.external_id ?? '외부 접수 번호 없음'}</li>)}</ul>
        {detail.server_facts.bookings.length === 0 && detail.server_facts.replacements.length === 0 && <p>저장된 예약·교체 기록이 없습니다.</p>}
        {detail.status === 'OPEN' && <button className="save-button" disabled={busy} onClick={() => void act('claim')}>내가 담당하기</button>}
        {detail.status === 'ASSIGNED' && detail.assigned_to === principalId && <form onSubmit={(event) => { event.preventDefault(); void act('resolve') }}><label htmlFor="resolution-note">처리 내용</label><textarea id="resolution-note" maxLength={1000} value={note} onChange={(event) => setNote(event.target.value)} disabled={busy} /><p>기록을 저장하면 고객의 AI 상담이 다시 열립니다. 예약과 배송 상태는 그대로 유지됩니다.</p><button className="save-button" disabled={busy || !note.trim()}>처리 완료·AI 상담 재개</button></form>}
        <h3>처리 이력</h3><ul className="record-list">{detail.events.map((event) => <li key={event.id}>{event.event} · {event.note ?? ''}<small>{event.created_at}</small></li>)}</ul>
      </>}</section>
    </div>
  </main>
}
