import { t, useLocale, localizeMessage, dateLocale } from './i18n'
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

const money = (value: number | null) => value === null ? t("미확정", "Unknown") : `$${(value / 1_000_000).toFixed(6)}`
const ratio = (count: number, total: number) => `${count}/${total}${t("건", " cases")} · ${total ? (count / total * 100).toFixed(1) : '0.0'}%`

export default function MultiturnEvaluationPanel({ refresh }: { refresh: number }) {
  useLocale()
  const labels: Record<string, string> = {
    booking_create: t("예약 생성", "Create booking"), booking_change: t("예약 변경", "Change booking"), replacement: t("부품 교체", "Parts & replacements"),
    handoff_resume: t("상담원 처리 후 재개", "Resume after agent resolution"), ko: t("한국어", "Korean"), en: t("영어", "English"), dev: t("개발용", "Development"), holdout: t("보류 평가", "Holdout"),
    completed: t("평가 종료 · 전체 통과", "Finished · All passed"), failed: t("평가 종료 · 실패 포함", "Finished · Includes failures"), interrupted: t("평가 중단 또는 진행 기록", "Interrupted or partial run"),
    unstarted: t("미실행", "Not started"), in_progress: t("완료 기록 없음", "No completion record"),
  }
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
          if (problem.detail?.code === 'EVIDENCE_LIMIT') throw new Error(t("파일이100개를 초과했습니다. 서버의 평가 폴더를 나눠 설정한 뒤 다시 조회해 주세요.", "More than 100 files were found. Split the server's evaluation directory and try again."))
          if (problem.detail?.code === 'EVIDENCE_DIRECTORY_UNAVAILABLE') throw new Error(t("서버의 평가 폴더를 읽을 수 없습니다. 폴더 경로와 읽기 권한을 확인해 주세요.", "Cannot read the server's evaluation directory. Check the path and read permissions."))
          throw new Error(t("여러 턴 평가를 불러오지 못했습니다. 이전 수치를 현재 결과로 표시하지 않습니다.", "Could not load multi-turn evaluations. Previous figures are not shown as current results."))
        }
        const data = await response.json() as { runs: Run[]; invalid_files: number }
        if (!cancelled) {
          setRuns(data.runs); setInvalid(data.invalid_files)
          setSelected(current => data.runs.some(run => run.run_id === current) ? current : data.runs[0]?.run_id ?? '')
        }
      } catch (failure) {
        if (!cancelled) setError(failure instanceof Error && !['TypeError', 'SyntaxError'].includes(failure.name) ? failure.message : t("여러 턴 평가를 불러오지 못했습니다. 이전 수치를 현재 결과로 표시하지 않습니다.", "Could not load multi-turn evaluations. Previous figures are not shown as current results."))
      } finally { if (!cancelled) setBusy(false) }
    }
    void load()
    return () => { cancelled = true }
  }, [refresh, retry])
  const run = runs.find(item => item.run_id === selected)
  const overall = run?.summary
  return <section aria-label={t("여러 턴 합성 평가 결과", "Multi-turn synthetic evaluation results")}>
    <h2>{t("여러 턴 평가", "Multi-turn evaluation")}</h2>
    <p>{t("추가 질문부터 고객 확인과 최종 처리까지 확인합니다. 모든 조직이 공유하는 합성 평가이며 실제 고객 성과가 아닙니다.", "Checks follow-up questions, customer confirmation and final processing. These shared synthetic evaluations do not measure real customer outcomes.")}</p>
    <p>{t("시험지마다 문장이 다르고 반복 실행은 독립된 새 사례가 아닙니다. 단일 응답 평가와 점수를 합산하지 않습니다.", "Each catalog uses different wording. Repeats are not independent new cases, and these scores are not combined with single-response evaluations.")}</p>
    {busy && <p role="status">{t("여러 턴 평가를 불러오고 있습니다.", "Loading multi-turn evaluations.")}</p>}
    {error && <><p role="alert">{localizeMessage(error)}</p><button className="text-button" onClick={() => setRetry(value => value + 1)}>{t("여러 턴 평가 다시 불러오기", "Reload multi-turn evaluations")}</button></>}
    {!busy && !error && invalid > 0 && <p role="alert">{t("검증을 통과하지 못한 여러 턴 평가 파일 ", "Invalid multi-turn evaluation files: ")}{invalid}{t("개를 제외했습니다.", " excluded.")}</p>}
    {!busy && !error && !runs.length && <p>{t("저장된 여러 턴 평가가 없습니다.", "No saved multi-turn evaluations.")}</p>}
    {!busy && !error && runs.length > 0 && <label>{t("여러 턴 평가 실행 선택", "Select multi-turn evaluation run")}<select value={selected} onChange={event => setSelected(event.target.value)}>{runs.map(item => <option key={item.run_id} value={item.run_id}>{new Date(item.started_at).toLocaleString(dateLocale(), { timeZone: 'Asia/Seoul' })} · {item.catalog_version} · {item.mode === 'fake' ? t("대역 절차 검사", "Scripted protocol checks") : item.model} · {item.planned_journeys}{t("건 · ", " items · ")}{labels[item.status] ?? item.status}</option>)}</select></label>}
    {!busy && !error && run && overall && <>
      <p><strong>{run.mode === 'fake' ? t("대역 절차 검사 · 실제 모델 품질 평가 아님", "Scripted protocol checks · Not a real-model quality evaluation") : `${run.model} · ${t("추론 설정", "Reasoning")} ${run.reasoning}`}</strong></p>
      <p>{run.catalog_version}{t(" · 사례 ", " · Cases: ")}{run.selection.journey_count}{t("종 × ", " types × ")}{run.selection.repeats}{t("회 반복 = 계획 ", " repeats = Planned: ")}{run.planned_journeys}{t("건 · ", " items · ")}{labels[run.status] ?? run.status}</p>
      <div className="ops-grid">
        <article className="record-panel"><h3>{t("최종 완료", "Final completion")}</h3><strong>{ratio(overall.final_completed, overall.planned)}</strong><p>{t("계획한 전체 사례 중 정확한 제안·고객 확인·저장 등 필수 검사를 모두 통과한 비율입니다. 미실행도 분모에 포함합니다.", "Share of all planned cases passing every required check, including correct proposals, customer confirmation and persistence. Cases not started remain in the denominator.")}</p></article>
        <article className="record-panel"><h3>{t("첫 응답 적절성", "First-response appropriateness")}</h3><p>{t("서버 처리 후 ", "After server processing: ")}<strong>{ratio(overall.first_turn_appropriate, overall.planned)}</strong></p><p>{t("원래 모델 선택 ", "Original model decision: ")}<strong>{overall.raw_first_turn_appropriate === undefined ? t("미측정 · 이전 보고서에 구분 없음", "Not measured · Older report does not distinguish this") : ratio(overall.raw_first_turn_appropriate, overall.planned)}</strong></p><p>{t("필요한 질문·읽기를 했는지 판정합니다. 서버가 복구한 질문과 모델의 원래 결정을 구분합니다.", "Checks whether the necessary questions and reads occurred. Server-recovered questions are distinguished from the model's original decisions.")}</p></article>
        <article className="record-panel"><h3>{t("실행 상태", "Execution status")}</h3><p>{t("종료 ", "Finished: ")}{overall.completed}{t("건 · 성공 ", " · Passed: ")}{overall.passed}{t("건 · 실패 ", " · Failed: ")}{overall.failed}{t("건", " items")}</p><p>{t("미실행 ", "Not started ")}{overall.unstarted}{t("건 · 완료 기록 없음 ", " · No completion record: ")}{overall.in_progress ?? overall.started - overall.completed}{t("건", " items")}</p><p>{t("평가가 종료됐다는 표시는 모든 사례가 성공했다는 뜻이 아닙니다.", "A finished evaluation does not mean that every case passed.")}</p></article>
      </div>
      <p>{t("평가 비용 ", "Evaluation cost: ")}<strong>{money(overall.cost_micro_usd)}</strong>{t(" · 사용량 미확인 ", " · Unknown usage: ")}{overall.unknown_cost ? t("있음", "Yes") : t("없음", "None")}</p>
      <p>{t("실패한 호출도 포함한 앱 추정 비용이며 청구서가 아닙니다. ", "App-estimated cost including failed calls; this is not an invoice. ")}{overall.unknown_cost && t(`미확인 호출은 0원으로 처리하지 않습니다. 기록된 호출 전 예약액 합계 ${money(overall.reserved_micro_usd)}는 실제 비용과 다르며, 중단된 호출의 예약액이 아직 기록되지 않았을 수 있습니다.`, `Unknown calls are not counted as free. Recorded pre-call reservations total ${money(overall.reserved_micro_usd)}; this is not actual cost, and interrupted calls may have unrecorded reservations.`)}</p>
      <p>{run.mode === 'fake' ? t("대역 결정", "Scripted decisions") : t("모델 호출", "Model calls")} {overall.model_calls}{t("회 · 입력/출력/추론 토큰 ", " · Input/output/reasoning tokens: ")}{overall.input_tokens ?? t("미확정", "Unknown")} / {overall.output_tokens ?? t("미확정", "Unknown")} / {overall.reasoning_tokens ?? t("미확정", "Unknown")}</p>
      <h3>{t("메시지 응답 시간", "Message response time")}</h3><p>{t("95백분위: ", "95th percentile: ")}{overall.turn_latency_p95_ms === null ? t("측정 안 됨", "Not measured") : `${overall.turn_latency_p95_ms.toFixed(1)} ms`}{t(". 측정 응답의95%가 이 시간 이하이며 작을수록 빠릅니다. 고객이 답을 생각하는 대기 시간은 포함하지 않습니다. ", ". 95% of measured responses took this long or less; lower is faster. Time spent waiting for the customer to answer is excluded. ")}{run.mode === 'fake' && t("대역 응답 시간은 실제 모델 속도가 아닙니다.", "Scripted response times do not represent real-model speed.")}</p>
      {([[t("업무별", "By workflow"), overall.by_family], [t("평가 구분별", "By evaluation split"), overall.by_split], [t("언어별", "By language"), overall.by_language]] as const).map(([title, groups]) => <div className="ops-table-wrap" key={title}><h3>{title}</h3><table><thead><tr><th scope="col">{t("구분", "Group")}</th><th scope="col">{t("최종 완료 / 계획", "Completed / Planned")}</th><th scope="col">{t("실패", "Failed")}</th><th scope="col">{t("미실행", "Not started")}</th><th scope="col">{t("비용", "Cost")}</th></tr></thead><tbody>{Object.entries(groups).map(([key, group]) => <tr key={key}><th scope="row">{labels[key] ?? key}</th><td>{group.final_completed}/{group.planned}</td><td>{group.failed}</td><td>{group.unstarted}</td><td>{money(group.cost_micro_usd)}</td></tr>)}</tbody></table></div>)}
      <h3>{t("실패·미완료 사례", "Failed & incomplete cases")}</h3>
      {!run.failures.length ? <p>{t("실패하거나 완료 기록이 없는 사례가 없습니다.", "No failed or incomplete cases.")}</p> : <div className="ops-table-wrap"><table><thead><tr><th scope="col">{t("사례", "Case")}</th><th scope="col">{t("업무", "Workflow")}</th><th scope="col">{t("구분", "Group")}</th><th scope="col">{t("결과", "Result")}</th></tr></thead><tbody>{run.failures.map(item => <tr key={`${item.journey_id}-${item.repetition}`}><th scope="row">{item.journey_id}{t(" · 반복 ", " · Repeat ")}{item.repetition}</th><td>{labels[item.family] ?? item.family}</td><td>{labels[item.language]} · {labels[item.split]}</td><td>{item.state === 'completed' ? t("실패", "Failed") : labels[item.state] ?? item.state}{item.error_code ? ` · ${item.error_code}` : ''}</td></tr>)}</tbody></table></div>}
      <details><summary>{t("평가 기록 정보", "Evaluation record details")}</summary><p>{t("실행 ID: ", "Run ID: ")}<code className="evidence-hash">{run.run_id}</code></p><p>{t("시험지 식별값: ", "Catalog hash: ")}<code className="evidence-hash">{run.catalog_sha256}</code></p><p>{t("실행 당시 코드 식별값: ", "Code hash at execution: ")}<code className="evidence-hash">{run.source_sha256}</code></p><p>{t("기록된 코드의 식별값이며 현재 코드와 같다는 보증이나 전자서명이 아닙니다.", "This identifies the recorded code. It is not a digital signature or a guarantee that the current code is identical.")}</p><p>{t("종료 시각: ", "Finished at: ")}{run.finished_at ? new Date(run.finished_at).toLocaleString(dateLocale(), { timeZone: 'Asia/Seoul' }) : t("기록 없음", "Not recorded")}</p></details>
    </>}
  </section>
}
