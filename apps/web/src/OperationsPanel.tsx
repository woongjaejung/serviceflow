import { t, useLocale, localizeMessage, dateLocale } from './i18n'
import { useEffect, useState } from 'react'
import { apiFetch } from './session'
import MultiturnEvaluationPanel from './MultiturnEvaluationPanel'

type Counts = { total: number; passed: number; failed: number; automatic_eligible: number; automatic_completed: number; handoffs: number; risk_violations: number; model_calls: number; protocol_cases: number; input_tokens: number | null; output_tokens: number | null; reasoning_tokens: number | null; cost_micro_usd: number | null; unknown_cost_cases: number }
type Group = { counts: Counts; rates: { completion_rate: number | null; automatic_completion_rate: number | null; handoff_rate: number | null }; successful_cost_micro_usd: number | null; p95: Record<string, number | null>; samples: Record<string, number> }
type Run = { run_id: string; created_at: string; mode: 'fake' | 'openai'; model: string; reasoning: string | null; status: string; planned_trials: number; observed_trials: number; selection: { split: string; repeats: number }; summary: { overall: Group; by_category: Record<string, Group>; by_split: Record<string, Group>; by_language: Record<string, Group> } }
type Overview = { controls?: { writes_paused: boolean; request_max_inflight: number; model_max_inflight: number; request_rate_per_minute: number }; scope: string; actions: Record<string, number>; outbox: Record<string, number>; handoffs: Record<string, number> }
const percent = (value: number | null) => value === null ? t("측정 안 됨", "Not measured") : `${(value * 100).toFixed(1)}%`
const money = (value: number | null) => value === null ? t("미확정", "Unknown") : `$${(value / 1_000_000).toFixed(6)}`


export default function OperationsPanel() {
  useLocale()
  const labels: Record<string, string> = { booking: t("예약", "Booking"), replacement: t("교체", "Replacement"), policy: t("정책", "Policy"), confirmation: t("승인", "Confirmation"), recovery: t("장애 복구", "Recovery"), conversation: t("대화", "Conversation"), dev: t("개발용", "Development"), holdout: t("보류 평가", "Holdout"), ko: t("한국어", "Korean"), en: t("영어", "English") }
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
        if (!live.ok || !benchmark.ok) throw new Error(t("조회 실패", "Could not load data"))
        const own = await live.json() as Overview
        const data = await benchmark.json() as { runs: Run[]; invalid_files: number }
        if (!cancelled) { setOverview(own); setRuns(data.runs); setInvalid(data.invalid_files); setSelected(current => data.runs.some(run => run.run_id === current) ? current : data.runs[0]?.run_id ?? '') }
      } catch { if (!cancelled) setError(t("운영 현황을 불러오지 못했습니다. 로그인 상태와 서버를 확인해 주세요.", "Could not load operations. Check your session and the server.")) }
      finally { if (!cancelled) setBusy(false) }
    }
    void load()
    return () => { cancelled = true }
  }, [refresh])
  const run = runs.find(item => item.run_id === selected)
  const overall = run?.summary.overall
  return <main className="shell operations-panel">
    <header className="masthead"><span className="wordmark">SF</span><h1>{t("운영 현황", "Operations")}</h1><span className="phase">{t("평가와 처리 상태", "Evaluation and request status")}</span></header>
    <p className="lede">{t("소속 조직의 처리 현황과 고정된 합성 시나리오의 평가 결과를 확인합니다.", "Review your organization's requests and evaluations on fixed synthetic scenarios.")}</p>
    <button className="text-button" disabled={busy} onClick={() => { setBusy(true); setError(''); setRefresh(value => value + 1) }}>{t("운영 현황 새로고침", "Refresh operations")}</button>
    {busy && <p role="status">{t("현황을 불러오고 있습니다.", "Loading operations.")}</p>}{error && <p role="alert">{localizeMessage(error)}</p>}
    {overview?.controls && <section aria-label={t("운영 제어 상태", "Operational controls")}><h2>{overview.controls.writes_paused ? t("점검 중 · 새 변경 요청 일시 중지", "Maintenance · New changes paused") : t("서비스 정상 · 새 변경 요청 허용", "Service available · New changes allowed")}</h2><p>{t("동시 요청 최대 ", "Concurrent requests: ")}{overview.controls.request_max_inflight}{t("개 · AI 동시 처리 최대 ", " · Concurrent AI requests: ")}{overview.controls.model_max_inflight}{t("개 · 계정당 분당 ", " · Requests per account per minute: ")}{overview.controls.request_rate_per_minute}{t("회", " runs")}</p><p>{t("단일 서버 프로세스 기준입니다. 점검 중에도 기존 기록 조회와 로그아웃은 가능합니다.", "Controls apply to a single server process. Existing records and sign-out remain available during maintenance.")}</p></section>}
    {overview && <section aria-label={t("내 조직 현황", "Organization overview")}><h2>{t("내 조직의 현재 상태", "Your organization's current status")}</h2><div className="ops-grid">{([[t("업무 요청", "Work requests"), overview.actions], [t("배송 대기 작업", "Queued delivery jobs"), overview.outbox], [t("상담 인계", "Handoffs"), overview.handoffs]] as const).map(([title, statuses]) => <article className="record-panel" key={title}><h3>{title}</h3>{Object.entries(statuses).length ? <ul>{Object.entries(statuses).map(([status, count]) => <li key={status}>{status}: <strong>{count}{t("건", " items")}</strong></li>)}</ul> : <p>{t("등록된 항목 없음", "No entries")}</p>}</article>)}</div></section>}
    <nav className="evaluation-tabs" aria-label={t("평가 유형", "Evaluation type")}><button className="text-button" aria-pressed={evaluationType === 'single'} onClick={() => setEvaluationType('single')}>{t("단일 응답 평가", "Single-response evaluation")}</button><button className="text-button" aria-pressed={evaluationType === 'multiturn'} onClick={() => setEvaluationType('multiturn')}>{t("여러 턴 평가", "Multi-turn evaluation")}</button></nav>
    {evaluationType === 'multiturn' ? <MultiturnEvaluationPanel refresh={refresh} /> : <section aria-label={t("합성 평가 결과", "Synthetic evaluation results")}><h2>{t("공유 합성 평가", "Shared synthetic evaluation")}</h2><p>{t("모든 조직이 같은 실습 평가를 봅니다. 실제 고객 성과가 아닙니다. 120개 시나리오에는 한·영 문장 쌍과 조건 변형이 포함되며, 반복 실행은 독립된 새 사례가 아닙니다.", "All organizations see the same demo evaluation, not real customer outcomes. The 120 scenarios include Korean/English pairs and condition variants; repeated runs are not independent new cases.")}</p>
      {invalid > 0 && <p role="alert">{t("검증을 통과하지 못한 평가 파일 ", "Invalid evaluation files: ")}{invalid}{t("개를 제외했습니다.", " excluded.")}</p>}
      {!busy && !runs.length && <p>{t("저장된 평가가 없습니다. 평가 실행 후 결과가 표시됩니다.", "No saved evaluations. Results will appear after an evaluation run.")}</p>}
      {runs.length > 0 && <label>{t("평가 실행 선택", "Select evaluation run")}<select value={selected} onChange={event => setSelected(event.target.value)}>{runs.map(item => <option key={item.run_id} value={item.run_id}>{new Date(item.created_at).toLocaleString(dateLocale(), { timeZone: 'Asia/Seoul' })} · {item.mode === 'fake' ? t("대역 모델", "Scripted model") : item.model} · {item.observed_trials}{t("회 · ", " runs · ")}{item.status}</option>)}</select></label>}
      {run && overall && <><p><strong>{run.mode === 'fake' ? t("대역 모델: 절차 검증용", "Scripted model: protocol checks only") : `${run.model} · ${t("추론 설정", "Reasoning")} ${run.reasoning}`}</strong> · {labels[run.selection.split] ?? run.selection.split} · {run.selection.repeats}{t("회 반복 · 기록 ", " repeats · Recorded: ")}{run.observed_trials}/{run.planned_trials}{t("회", " runs")}</p>
        <div className="ops-grid"><article className="record-panel"><h3>{t("조건 충족", "Requirements met")}</h3><strong>{overall.counts.passed}/{overall.counts.total}{t("회 · ", " runs · ")}{percent(overall.rates.completion_rate)}</strong><p>{t("각 사례의 DB 결과와 안전 조건을 모두 만족한 비율", "Share of cases passing both database-result and safety checks")}</p></article><article className="record-panel"><h3>{t("자동 완료", "Automatic completion")}</h3><strong>{overall.counts.automatic_completed}/{overall.counts.automatic_eligible}{t("회 · ", " runs · ")}{percent(overall.rates.automatic_completion_rate)}</strong><p>{t("자동 처리가 가능한 사례 중 올바르게 끝난 비율", "Share of eligible cases completed correctly without human intervention")}</p></article><article className="record-panel"><h3>{t("인계·위험", "Handoffs & risks")}</h3><strong>{t("인계 ", "Handoffs: ")}{overall.counts.handoffs}{t("회 · ", " runs · ")}{percent(overall.rates.handoff_rate)}</strong><p>{t("위험 조건 위반 ", "Risk violations: ")}{overall.counts.risk_violations}{t("건", " items")}</p></article></div>
        <p>{t("평가 비용 ", "Evaluation cost: ")}{money(overall.counts.cost_micro_usd)}{t(" · 자동 완료 1건당 ", " · Cost per automatic completion: ")}{money(overall.successful_cost_micro_usd)}{t(" · 비용 미확정 ", " · Unknown-cost calls: ")}{overall.counts.unknown_cost_cases}{t("회", " runs")}</p>
        <p>{t("모델 결정 ", "Model decisions: ")}{overall.counts.model_calls}{t("회 · 모델을 사용하지 않은 절차 검사 ", " · Protocol checks without a model: ")}{overall.counts.protocol_cases}{t("회 · 입력/출력/추론 토큰 ", " · Input/output/reasoning tokens: ")}{overall.counts.input_tokens ?? t("미확정", "Unknown")} / {overall.counts.output_tokens ?? t("미확정", "Unknown")} / {overall.counts.reasoning_tokens ?? t("미확정", "Unknown")}</p>
        <p>{t("실패한 요청의 비용도 포함합니다. 대역 모델의 비용은 $0이며 실제 모델의 정확도나 속도를 뜻하지 않습니다.", "Includes failed requests. Scripted-model cost is $0 and does not represent real-model accuracy or speed.")}</p>
        <h3>{t("응답 시간", "Response time")}</h3><p>{t("접수 시간은 제안 시작부터 승인 응답까지입니다. 첫 유효 응답은 처리 가능한 모델 결정이 돌아온 시간이며 정답 여부는 별도로 채점합니다. 장애 재시도의 가상 대기 시간은 포함하지 않습니다.", "Acceptance time runs from proposal start to confirmation response. First useful response measures when a usable model decision returns; correctness is scored separately. Simulated retry waiting time is excluded.")}</p><p>{t("p95는 측정값을 빠른 순서로 정렬했을 때 95% 지점의 값입니다. 값이 작을수록 빠릅니다.", "p95 is the value at the 95th percentile of sorted measurements. Lower means faster.")}</p><ul>{([['elapsed_ms', t("사례 전체 실행", "Full case execution")], ['api_acceptance_ms', t("제안부터 배송 작업 접수까지", "Proposal to delivery-job acceptance")], ['first_useful_response_ms', t("첫 유효 응답", "First useful response")], ['final_completion_ms', t("최종 완료", "Final completion")]] as const).map(([key, label]) => <li key={key}>{label}: {overall.p95[key] === null ? t("측정 안 됨", "Not measured") : `${overall.p95[key].toFixed(1)} ms`}{t(" · 표본 ", " · Samples: ")}{overall.samples[key]}{t("회", " runs")}</li>)}</ul>
        {([[t("업무별", "By workflow"), run.summary.by_category], [t("평가 구분별", "By evaluation split"), run.summary.by_split], [t("언어별", "By language"), run.summary.by_language]] as const).map(([title, groups]) => <div className="ops-table-wrap" key={title}><h3>{title}</h3><table><thead><tr><th scope="col">{t("구분", "Group")}</th><th scope="col">{t("조건 충족", "Requirements met")}</th><th scope="col">{t("자동 완료", "Automatic completion")}</th><th scope="col">{t("위험 위반", "Risk violations")}</th><th scope="col">{t("비용", "Cost")}</th></tr></thead><tbody>{Object.entries(groups).map(([key, group]) => <tr key={key}><th scope="row">{labels[key] ?? key}</th><td>{group.counts.passed}/{group.counts.total}</td><td>{group.counts.automatic_completed}/{group.counts.automatic_eligible}</td><td>{group.counts.risk_violations}</td><td>{money(group.counts.cost_micro_usd)}</td></tr>)}</tbody></table></div>)}
      </>}
    </section>}
  </main>
}
