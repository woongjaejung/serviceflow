import { useEffect, useState } from 'react'
import { apiFetch } from './session'
import MultiturnEvaluationPanel from './MultiturnEvaluationPanel'

type Counts = { total: number; passed: number; failed: number; automatic_eligible: number; automatic_completed: number; handoffs: number; risk_violations: number; model_calls: number; protocol_cases: number; input_tokens: number | null; output_tokens: number | null; reasoning_tokens: number | null; cost_micro_usd: number | null; unknown_cost_cases: number }
type Group = { counts: Counts; rates: { completion_rate: number | null; automatic_completion_rate: number | null; handoff_rate: number | null }; successful_cost_micro_usd: number | null; p95: Record<string, number | null>; samples: Record<string, number> }
type Run = { run_id: string; created_at: string; mode: 'fake' | 'openai'; model: string; reasoning: string | null; status: string; planned_trials: number; observed_trials: number; selection: { split: string; repeats: number }; summary: { overall: Group; by_category: Record<string, Group>; by_split: Record<string, Group>; by_language: Record<string, Group> } }
type Overview = { controls?: { writes_paused: boolean; request_max_inflight: number; model_max_inflight: number; request_rate_per_minute: number }; scope: string; actions: Record<string, number>; outbox: Record<string, number>; handoffs: Record<string, number> }
const percent = (value: number | null) => value === null ? '측정 안 됨' : `${(value * 100).toFixed(1)}%`
const money = (value: number | null) => value === null ? '미확정' : `$${(value / 1_000_000).toFixed(6)}`
const labels: Record<string, string> = { booking: '예약', replacement: '교체', policy: '정책', confirmation: '승인', recovery: '장애 복구', conversation: '대화', dev: '개발용', holdout: '보류 평가', ko: '한국어', en: '영어' }

export default function OperationsPanel() {
  const [evaluationType, setEvaluationType] = useState<'single' | 'multiturn'>('single')
  const [overview, setOverview] = useState<Overview | null>(null)
  const [runs, setRuns] = useState<Run[]>([])
  const [selected, setSelected] = useState('')
  const [invalid, setInvalid] = useState(0)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    let cancelled = false
    async function load() {
      try {
        const [live, benchmark] = await Promise.all([apiFetch('/api/ops/overview'), apiFetch('/api/ops/evaluations')])
        if (!live.ok || !benchmark.ok) throw new Error('조회 실패')
        const own = await live.json() as Overview
        const data = await benchmark.json() as { runs: Run[]; invalid_files: number }
        if (!cancelled) { setOverview(own); setRuns(data.runs); setInvalid(data.invalid_files); setSelected(current => data.runs.some(run => run.run_id === current) ? current : data.runs[0]?.run_id ?? '') }
      } catch { if (!cancelled) setError('운영 현황을 불러오지 못했습니다. 로그인 상태와 서버를 확인해 주세요.') }
      finally { if (!cancelled) setBusy(false) }
    }
    void load()
    return () => { cancelled = true }
  }, [refresh])
  const run = runs.find(item => item.run_id === selected)
  const overall = run?.summary.overall
  return <main className="shell operations-panel">
    <header className="masthead"><span className="wordmark">SF</span><h1>운영 현황</h1><span className="phase">평가와 처리 상태</span></header>
    <p className="lede">소속 조직의 처리 현황과 고정된 합성 시나리오의 평가 결과를 확인합니다.</p>
    <button className="text-button" disabled={busy} onClick={() => { setBusy(true); setError(''); setRefresh(value => value + 1) }}>운영 현황 새로고침</button>
    {busy && <p role="status">현황을 불러오고 있습니다.</p>}{error && <p role="alert">{error}</p>}
    {overview?.controls && <section aria-label="운영 제어 상태"><h2>{overview.controls.writes_paused ? '점검 중 · 새 변경 요청 일시 중지' : '서비스 정상 · 새 변경 요청 허용'}</h2><p>동시 요청 최대 {overview.controls.request_max_inflight}개 · AI 동시 처리 최대 {overview.controls.model_max_inflight}개 · 계정당 분당 {overview.controls.request_rate_per_minute}회</p><p>단일 서버 프로세스 기준입니다. 점검 중에도 기존 기록 조회와 로그아웃은 가능합니다.</p></section>}
    {overview && <section aria-label="내 조직 현황"><h2>내 조직의 현재 상태</h2><div className="ops-grid">{([['업무 요청', overview.actions], ['배송 대기 작업', overview.outbox], ['상담 인계', overview.handoffs]] as const).map(([title, statuses]) => <article className="record-panel" key={title}><h3>{title}</h3>{Object.entries(statuses).length ? <ul>{Object.entries(statuses).map(([status, count]) => <li key={status}>{status}: <strong>{count}건</strong></li>)}</ul> : <p>등록된 항목 없음</p>}</article>)}</div></section>}
    <nav aria-label="평가 유형"><button className="text-button" aria-pressed={evaluationType === 'single'} onClick={() => setEvaluationType('single')}>단일 응답 평가</button><button className="text-button" aria-pressed={evaluationType === 'multiturn'} onClick={() => setEvaluationType('multiturn')}>여러 턴 평가</button></nav>
    {evaluationType === 'multiturn' ? <MultiturnEvaluationPanel refresh={refresh} /> : <section aria-label="합성 평가 결과"><h2>공유 합성 평가</h2><p>모든 조직이 같은 실습 평가를 봅니다. 실제 고객 성과가 아닙니다. 120개 시나리오에는 한·영 문장 쌍과 조건 변형이 포함되며, 반복 실행은 독립된 새 사례가 아닙니다.</p>
      {invalid > 0 && <p role="alert">검증을 통과하지 못한 평가 파일 {invalid}개를 제외했습니다.</p>}
      {!busy && !runs.length && <p>저장된 평가가 없습니다. 평가 실행 후 결과가 표시됩니다.</p>}
      {runs.length > 0 && <label>평가 실행 선택<select value={selected} onChange={event => setSelected(event.target.value)}>{runs.map(item => <option key={item.run_id} value={item.run_id}>{new Date(item.created_at).toLocaleString()} · {item.mode === 'fake' ? '대역 모델' : item.model} · {item.observed_trials}회 · {item.status}</option>)}</select></label>}
      {run && overall && <><p><strong>{run.mode === 'fake' ? '대역 모델: 절차 검증용' : `${run.model} · 추론 설정 ${run.reasoning}`}</strong> · {labels[run.selection.split] ?? run.selection.split} · {run.selection.repeats}회 반복 · 기록 {run.observed_trials}/{run.planned_trials}회</p>
        <div className="ops-grid"><article className="record-panel"><h3>조건 충족</h3><strong>{overall.counts.passed}/{overall.counts.total}회 · {percent(overall.rates.completion_rate)}</strong><p>각 사례의 DB 결과와 안전 조건을 모두 만족한 비율</p></article><article className="record-panel"><h3>자동 완료</h3><strong>{overall.counts.automatic_completed}/{overall.counts.automatic_eligible}회 · {percent(overall.rates.automatic_completion_rate)}</strong><p>자동 처리가 가능한 사례 중 올바르게 끝난 비율</p></article><article className="record-panel"><h3>인계·위험</h3><strong>인계 {overall.counts.handoffs}회 · {percent(overall.rates.handoff_rate)}</strong><p>위험 조건 위반 {overall.counts.risk_violations}건</p></article></div>
        <p>평가 비용 {money(overall.counts.cost_micro_usd)} · 자동 완료 1건당 {money(overall.successful_cost_micro_usd)} · 비용 미확정 {overall.counts.unknown_cost_cases}회</p>
        <p>모델 결정 {overall.counts.model_calls}회 · 모델을 사용하지 않은 절차 검사 {overall.counts.protocol_cases}회 · 입력/출력/추론 토큰 {overall.counts.input_tokens ?? '미확정'} / {overall.counts.output_tokens ?? '미확정'} / {overall.counts.reasoning_tokens ?? '미확정'}</p>
        <p>실패한 요청의 비용도 포함합니다. 대역 모델의 비용은 $0이며 실제 모델의 정확도나 속도를 뜻하지 않습니다.</p>
        <h3>응답 시간</h3><p>접수 시간은 제안 시작부터 승인 응답까지입니다. 첫 유효 응답은 처리 가능한 모델 결정이 돌아온 시간이며 정답 여부는 별도로 채점합니다. 장애 재시도의 가상 대기 시간은 포함하지 않습니다.</p><p>p95는 측정값을 빠른 순서로 정렬했을 때 95% 지점의 값입니다. 값이 작을수록 빠릅니다.</p><ul>{([['elapsed_ms', '사례 전체 실행'], ['api_acceptance_ms', '제안부터 배송 작업 접수까지'], ['first_useful_response_ms', '첫 유효 응답'], ['final_completion_ms', '최종 완료']] as const).map(([key, label]) => <li key={key}>{label}: {overall.p95[key] === null ? '측정 안 됨' : `${overall.p95[key].toFixed(1)} ms`} · 표본 {overall.samples[key]}회</li>)}</ul>
        {([['업무별', run.summary.by_category], ['평가 구분별', run.summary.by_split], ['언어별', run.summary.by_language]] as const).map(([title, groups]) => <div className="ops-table-wrap" key={title}><h3>{title}</h3><table><thead><tr><th scope="col">구분</th><th scope="col">조건 충족</th><th scope="col">자동 완료</th><th scope="col">위험 위반</th><th scope="col">비용</th></tr></thead><tbody>{Object.entries(groups).map(([key, group]) => <tr key={key}><th scope="row">{labels[key] ?? key}</th><td>{group.counts.passed}/{group.counts.total}</td><td>{group.counts.automatic_completed}/{group.counts.automatic_eligible}</td><td>{group.counts.risk_violations}</td><td>{money(group.counts.cost_micro_usd)}</td></tr>)}</tbody></table></div>)}
      </>}
    </section>}
  </main>
}
