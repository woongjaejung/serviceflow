import { useEffect, useState } from 'react'
import { apiFetch } from './session'

type Metrics = {
  planned: number; started: number; completed: number; passed: number; failed: number
  unstarted: number; in_progress?: number; first_turn_appropriate: number
  raw_first_turn_appropriate?: number; final_completed: number; completion_rate: number
  model_calls: number; turn_latency_p95_ms: number | null; unknown_cost: boolean
  cost_micro_usd: number | null; reserved_micro_usd: number
  input_tokens: number | null; output_tokens: number | null; reasoning_tokens: number | null
}
type Failure = {
  journey_id: string; repetition: number; family: string; language: string; split: string
  state: string; error_code: string | null
}
type Run = {
  run_id: string; started_at: string; finished_at: string | null
  catalog_version: string; catalog_sha256: string; source_sha256: string
  mode: 'live' | 'fake'; adapter_kind: 'provider' | 'scripted_protocol'
  model: string | null; reasoning: string | null; status: string
  selection: { journey_count: number; repeats: number }; planned_journeys: number
  summary: Metrics & { by_family: Record<string, Metrics>; by_language: Record<string, Metrics>; by_split: Record<string, Metrics> }
  failures: Failure[]
}
const labels: Record<string, string> = {
  booking_create: '예약 생성', booking_change: '예약 변경', replacement: '부품 교체',
  handoff_resume: '상담원 처리 후 재개', ko: '한국어', en: '영어', dev: '개발용', holdout: '보류 평가',
  completed: '평가 종료 · 전체 통과', failed: '평가 종료 · 실패 포함', interrupted: '평가 중단 또는 진행 기록',
  unstarted: '미실행', in_progress: '완료 기록 없음',
}
const money = (value: number | null) => value === null ? '미확정' : `$${(value / 1_000_000).toFixed(6)}`
const ratio = (count: number, total: number) => `${count}/${total}건 · ${total ? (count / total * 100).toFixed(1) : '0.0'}%`

export default function MultiturnEvaluationPanel({ refresh }: { refresh: number }) {
  const [runs, setRuns] = useState<Run[]>([])
  const [selected, setSelected] = useState('')
  const [invalid, setInvalid] = useState(0)
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let cancelled = false
    async function load() {
      setBusy(true); setError(''); setRuns([]); setInvalid(0)
      try {
        const response = await apiFetch('/api/ops/multiturn-evaluations')
        if (!response.ok) {
          const problem = await response.json().catch(() => ({})) as { detail?: { code?: string } }
          if (problem.detail?.code === 'EVIDENCE_LIMIT') throw new Error('파일이100개를 초과했습니다. 서버의 평가 폴더를 나눠 설정한 뒤 다시 조회해 주세요.')
          if (problem.detail?.code === 'EVIDENCE_DIRECTORY_UNAVAILABLE') throw new Error('서버의 평가 폴더를 읽을 수 없습니다. 폴더 경로와 읽기 권한을 확인해 주세요.')
          throw new Error('여러 턴 평가를 불러오지 못했습니다. 이전 수치를 현재 결과로 표시하지 않습니다.')
        }
        const data = await response.json() as { runs: Run[]; invalid_files: number }
        if (!cancelled) {
          setRuns(data.runs); setInvalid(data.invalid_files)
          setSelected(current => data.runs.some(run => run.run_id === current) ? current : data.runs[0]?.run_id ?? '')
        }
      } catch (failure) {
        if (!cancelled) setError(failure instanceof Error && !['TypeError', 'SyntaxError'].includes(failure.name) ? failure.message : '여러 턴 평가를 불러오지 못했습니다. 이전 수치를 현재 결과로 표시하지 않습니다.')
      } finally { if (!cancelled) setBusy(false) }
    }
    void load()
    return () => { cancelled = true }
  }, [refresh, retry])
  const run = runs.find(item => item.run_id === selected)
  const overall = run?.summary
  return <section aria-label="여러 턴 합성 평가 결과">
    <h2>여러 턴 평가</h2>
    <p>추가 질문부터 고객 확인과 최종 처리까지 확인합니다. 모든 조직이 공유하는 합성 평가이며 실제 고객 성과가 아닙니다.</p>
    <p>시험지마다 문장이 다르고 반복 실행은 독립된 새 사례가 아닙니다. 단일 응답 평가와 점수를 합산하지 않습니다.</p>
    {busy && <p role="status">여러 턴 평가를 불러오고 있습니다.</p>}
    {error && <><p role="alert">{error}</p><button className="text-button" onClick={() => setRetry(value => value + 1)}>여러 턴 평가 다시 불러오기</button></>}
    {!busy && !error && invalid > 0 && <p role="alert">검증을 통과하지 못한 여러 턴 평가 파일 {invalid}개를 제외했습니다.</p>}
    {!busy && !error && !runs.length && <p>저장된 여러 턴 평가가 없습니다.</p>}
    {!busy && !error && runs.length > 0 && <label>여러 턴 평가 실행 선택<select value={selected} onChange={event => setSelected(event.target.value)}>{runs.map(item => <option key={item.run_id} value={item.run_id}>{new Date(item.started_at).toLocaleString()} · {item.catalog_version} · {item.mode === 'fake' ? '대역 절차 검사' : item.model} · {item.planned_journeys}건 · {labels[item.status] ?? item.status}</option>)}</select></label>}
    {!busy && !error && run && overall && <>
      <p><strong>{run.mode === 'fake' ? '대역 절차 검사 · 실제 모델 품질 평가 아님' : `${run.model} · 추론 설정 ${run.reasoning}`}</strong></p>
      <p>{run.catalog_version} · 사례 {run.selection.journey_count}종 × {run.selection.repeats}회 반복 = 계획 {run.planned_journeys}건 · {labels[run.status] ?? run.status}</p>
      <div className="ops-grid">
        <article className="record-panel"><h3>최종 완료</h3><strong>{ratio(overall.final_completed, overall.planned)}</strong><p>계획한 전체 사례 중 정확한 제안·고객 확인·저장 등 필수 검사를 모두 통과한 비율입니다. 미실행도 분모에 포함합니다.</p></article>
        <article className="record-panel"><h3>첫 응답 적절성</h3><p>서버 처리 후 <strong>{ratio(overall.first_turn_appropriate, overall.planned)}</strong></p><p>원래 모델 선택 <strong>{overall.raw_first_turn_appropriate === undefined ? '미측정 · 이전 보고서에 구분 없음' : ratio(overall.raw_first_turn_appropriate, overall.planned)}</strong></p><p>필요한 질문·읽기를 했는지 판정합니다. 서버가 복구한 질문과 모델의 원래 결정을 구분합니다.</p></article>
        <article className="record-panel"><h3>실행 상태</h3><p>종료 {overall.completed}건 · 성공 {overall.passed}건 · 실패 {overall.failed}건</p><p>미실행 {overall.unstarted}건 · 완료 기록 없음 {overall.in_progress ?? overall.started - overall.completed}건</p><p>평가가 종료됐다는 표시는 모든 사례가 성공했다는 뜻이 아닙니다.</p></article>
      </div>
      <p>평가 비용 <strong>{money(overall.cost_micro_usd)}</strong> · 사용량 미확인 {overall.unknown_cost ? '있음' : '없음'}</p>
      <p>실패한 호출도 포함한 앱 추정 비용이며 청구서가 아닙니다. {overall.unknown_cost && `미확인 호출은 0원으로 처리하지 않습니다. 기록된 호출 전 예약액 합계 ${money(overall.reserved_micro_usd)}는 실제 비용과 다르며, 중단된 호출의 예약액이 아직 기록되지 않았을 수 있습니다.`}</p>
      <p>{run.mode === 'fake' ? '대역 결정' : '모델 호출'} {overall.model_calls}회 · 입력/출력/추론 토큰 {overall.input_tokens ?? '미확정'} / {overall.output_tokens ?? '미확정'} / {overall.reasoning_tokens ?? '미확정'}</p>
      <h3>메시지 응답 시간</h3><p>95백분위: {overall.turn_latency_p95_ms === null ? '측정 안 됨' : `${overall.turn_latency_p95_ms.toFixed(1)} ms`}. 측정 응답의95%가 이 시간 이하이며 작을수록 빠릅니다. 고객이 답을 생각하는 대기 시간은 포함하지 않습니다. {run.mode === 'fake' && '대역 응답 시간은 실제 모델 속도가 아닙니다.'}</p>
      {([['업무별', overall.by_family], ['평가 구분별', overall.by_split], ['언어별', overall.by_language]] as const).map(([title, groups]) => <div className="ops-table-wrap" key={title}><h3>{title}</h3><table><thead><tr><th scope="col">구분</th><th scope="col">최종 완료 / 계획</th><th scope="col">실패</th><th scope="col">미실행</th><th scope="col">비용</th></tr></thead><tbody>{Object.entries(groups).map(([key, group]) => <tr key={key}><th scope="row">{labels[key] ?? key}</th><td>{group.final_completed}/{group.planned}</td><td>{group.failed}</td><td>{group.unstarted}</td><td>{money(group.cost_micro_usd)}</td></tr>)}</tbody></table></div>)}
      <h3>실패·미완료 사례</h3>
      {!run.failures.length ? <p>실패하거나 완료 기록이 없는 사례가 없습니다.</p> : <div className="ops-table-wrap"><table><thead><tr><th scope="col">사례</th><th scope="col">업무</th><th scope="col">구분</th><th scope="col">결과</th></tr></thead><tbody>{run.failures.map(item => <tr key={`${item.journey_id}-${item.repetition}`}><th scope="row">{item.journey_id} · 반복 {item.repetition}</th><td>{labels[item.family] ?? item.family}</td><td>{labels[item.language]} · {labels[item.split]}</td><td>{item.state === 'completed' ? '실패' : labels[item.state] ?? item.state}{item.error_code ? ` · ${item.error_code}` : ''}</td></tr>)}</tbody></table></div>}
      <details><summary>평가 기록 정보</summary><p>실행 ID: <code className="evidence-hash">{run.run_id}</code></p><p>시험지 식별값: <code className="evidence-hash">{run.catalog_sha256}</code></p><p>실행 당시 코드 식별값: <code className="evidence-hash">{run.source_sha256}</code></p><p>기록된 코드의 식별값이며 현재 코드와 같다는 보증이나 전자서명이 아닙니다.</p><p>종료 시각: {run.finished_at ? new Date(run.finished_at).toLocaleString() : '기록 없음'}</p></details>
    </>}
  </section>
}
