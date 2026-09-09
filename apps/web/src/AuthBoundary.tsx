import LanguageSwitcher from './LanguageSwitcher'
import { t, useLocale, localizeMessage } from './i18n'
import { useEffect, useRef, useState } from 'react'
import ServiceIcon, { type ServiceIconName } from './ServiceIcon'
import App from './App'
import BookingPanel from './BookingPanel'
import ConversationPanel from './ConversationPanel'
import ReplacementPanel from './ReplacementPanel'
import StaffPanel from './StaffPanel'
import OperationsPanel from './OperationsPanel'
import { apiFetch, SESSION_CREDENTIAL, setCsrfToken, type CustomerIdentity } from './session'

type User = { id: string; subject: string; role: 'customer' | 'agent'; display_name: string; tenant_id: string; customer_id: string | null }
type SessionInfo = { mode: 'synthetic' | 'oidc' | 'disabled'; authenticated: boolean; user?: User; csrf_token?: string }

export default function AuthBoundary() {
  useLocale()
  const [session, setSession] = useState<SessionInfo | null>(null)
  const [identity, setIdentity] = useState<CustomerIdentity | undefined>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [customerView, setCustomerView] = useState<'conversation' | 'booking' | 'replacement'>('conversation')
  const workspaceRef = useRef<HTMLDivElement>(null)
  const [staffView, setStaffView] = useState<'handoffs' | 'operations'>('handoffs')
  useEffect(() => {
    let cancelled = false
    void apiFetch('/api/auth/session').then(async (response) => {
      if (!response.ok) throw new Error(t("로그인 상태를 확인하지 못했습니다.", "Could not check your sign-in status."))
      const info = await response.json() as SessionInfo
      if (cancelled) return
      setCsrfToken(info.csrf_token ?? null)
      if (info.user?.role === 'customer' && info.user.customer_id) {
        setIdentity({ subject: info.user.subject, token: SESSION_CREDENTIAL, tenant_id: info.user.tenant_id, customer_id: info.user.customer_id, customer_name: info.user.display_name, tenant_name: t("내 조직", "My organization") })
      }
      setSession(info)
    }).catch(() => { if (!cancelled) setError(t("로그인 상태를 확인하지 못했습니다. 서버를 확인한 뒤 새로고침해 주세요.", "Could not check your sign-in status. Check the server and refresh the page.")) })
    return () => { cancelled = true }
  }, [])

  async function logout() {
    setBusy(true)
    setError('')
    try {
      const response = await apiFetch('/api/auth/logout', { method: 'POST' })
      if (!response.ok) throw new Error(t("로그아웃 실패", "Sign-out failed"))
      setCsrfToken(null)
      window.location.assign('/')
    } catch { setError(t("로그아웃 결과를 확인하지 못했습니다. 다시 시도해 주세요.", "Could not confirm sign-out. Please try again.")); setBusy(false) }
  }

  if (session?.mode === 'synthetic') return <><div className="demo-language-bar"><LanguageSwitcher /></div><App /></>
  if (!session?.authenticated || !session.user) return <main className="login-page">
    <section className="login-story" aria-labelledby="login-title">
      <a href="/" className="brand"><span className="brand-mark"><ServiceIcon name="spark" /></span>serviceflow<span className="brand-period">.</span></a>
      <div className="login-copy"><p className="eyebrow">{t('더 가볍게, 더 세심하게.', 'LESS FRICTION. MORE CARE.')}</p><h1 id="login-title">{t("일상의 불편을,", "Everyday care,")}<br /><em>{t("가볍게.", "made simple.")}</em></h1><p>{t("궁금한 순간부터 해결되는 순간까지.", "From your first question to the final resolution.")}<br />{t("나의 제품을 위한 상담과 예약을 한곳에서.", "Support and bookings for your products, all in one place.")}</p></div>
      <div className="care-orbit" aria-hidden="true"><div className="orbit-ring ring-one" /><div className="orbit-ring ring-two" /><div className="orbit-center"><ServiceIcon name="spark" /></div><div className="orbit-label orbit-chat"><ServiceIcon name="chat" />{t(" 편하게 묻고", " Ask with ease")}</div><div className="orbit-label orbit-calendar"><ServiceIcon name="calendar" />{t(" 간편하게 예약하고", " Book in moments")}</div><div className="orbit-label orbit-check"><ServiceIcon name="check" />{t(" 끝까지 확인하고", " Follow through")}</div></div>
      <p className="login-footnote">{t('처음부터 끝까지, 세심한 서비스.', 'Thoughtful service, from start to finish.')}</p>
    </section>
    <section className="login-entry" aria-labelledby="welcome-title"><LanguageSwitcher /><div className="login-card">
      <span className="entry-symbol"><ServiceIcon name="arrow" /></span><p className="section-label">{t('나의 서비스 공간', 'YOUR SERVICE SPACE')}</p><h2 id="welcome-title">{t("다시 만나 반가워요.", "Welcome back.")}</h2><p className="lede">{t("로그인하고 나의 상담을 이어가세요.", "Sign in to pick up your conversation.")}<br />{t("상담원은 담당 업무 공간으로 연결됩니다.", "Support agents will enter their team workspace.")}</p>
      {error && <p className="message error-copy" role="alert">{localizeMessage(error)}</p>}
      {!session && !error && <p role="status">{t("로그인 상태를 확인하고 있습니다.", "Checking your sign-in status.")}</p>}
      {session?.mode === 'oidc' && <a className="save-button login-link" href="/api/auth/login">{t("로그인 ", "Sign in ")}<ServiceIcon name="arrow" /></a>}
      {session?.mode === 'disabled' && <p>{t("로그인 서비스가 아직 설정되지 않았습니다.", "Sign-in has not been configured yet.")}</p>}
      <div className="login-disclosure"><span className="demo-dot" /><p><strong>{t("직접 경험하는 서비스 데모", "An interactive service demo")}</strong><br />{t("제품과 배송 정보는 합성 자료입니다.", "Product and delivery details are synthetic.")}<br />{t("실제 방문이나 배송은 이루어지지 않습니다.", "No real visits or deliveries take place.")}</p></div>
    </div><span className="login-copyright">{t('SERVICEFLOW / 로컬 데모', 'SERVICEFLOW / LOCAL DEMO')}</span></section>
  </main>

  const isStaff = session.user.role === 'agent'
  const navigation: { id: string; label: string; detail: string; icon: ServiceIconName }[] = isStaff
    ? [{ id: 'handoffs', label: t("상담 인계", "Handoffs"), detail: t("고객과 이어지는 업무", "Keep customer care moving"), icon: 'chat' }, { id: 'operations', label: t("운영 현황", "Operations"), detail: t("처리 상태와 품질 평가", "Request status and quality evaluation"), icon: 'chart' }]
    : [{ id: 'conversation', label: t("대화형 상담", "Conversations"), detail: t("무엇이든 편하게 물어보세요", "What can we help you with?"), icon: 'chat' }, { id: 'booking', label: t("방문 예약", "Bookings"), detail: t("나에게 맞는 시간 선택", "Find a time that works for you"), icon: 'calendar' }, { id: 'replacement', label: t("부품 교체", "Parts & replacements"), detail: t("필요한 부품과 접수 확인", "Choose parts and track requests"), icon: 'package' }]
  const activeView = isStaff ? staffView : customerView
  function navigate(id: string) {
    if (isStaff) setStaffView(id as typeof staffView)
    else setCustomerView(id as typeof customerView)
    requestAnimationFrame(() => {
      window.scrollTo({ top: 0, behavior: 'instant' })
      workspaceRef.current?.focus({ preventScroll: true })
    })
  }

  return <div className="app-frame">
    <a className="skip-link" href="#workspace-content">{t("본문으로 이동", "Skip to content")}</a>
    <aside className="workspace-sidebar">
      <a href="/" className="brand" aria-label={t("ServiceFlow 첫 화면", "ServiceFlow home")}><span className="brand-mark"><ServiceIcon name="spark" /></span>serviceflow<span className="brand-period">.</span></a>
      <div className="sidebar-section"><p className="eyebrow">{isStaff ? t('팀 워크스페이스', 'TEAM WORKSPACE') : t('나의 서비스 공간', 'MY SERVICE SPACE')}</p><nav aria-label={isStaff ? t("상담원 메뉴", "Agent navigation") : t("고객 메뉴", "Customer navigation")}>{navigation.map(item => <button type="button" key={item.id} className="workspace-nav-item" aria-label={item.label} aria-current={activeView === item.id ? 'page' : undefined} onClick={() => navigate(item.id)}><ServiceIcon name={item.icon} /><span><strong>{item.label}</strong><small>{item.detail}</small></span>{activeView === item.id && <span className="nav-active-dot" />}</button>)}</nav></div>
      <div className="sidebar-note"><span className="demo-badge">{t('체험 데모', 'INTERACTIVE DEMO')}</span><h2>{t("작은 질문에서", "From a small question")}<br />{t("완료의 순간까지.", "to a happy resolution.")}</h2><p>{t("합성 데이터로 경험하는", "Your personal service space,")}<br />{t("나만의 서비스 공간입니다.", "powered by synthetic demo data.")}</p><ServiceIcon name="spark" /></div>
      <div className="sidebar-profile"><span className="profile-avatar">{session.user.display_name.slice(0, 1).toUpperCase()}</span><div><strong>{session.user.display_name}</strong><small>{isStaff ? t("상담원", "Support agent") : t("고객", "Customer")}{t("으로 로그인됨", " account")}</small></div><button type="button" className="logout-button" aria-label={busy ? t("로그아웃 중…", "Signing out…") : t("로그아웃", "Sign out")} title={t("로그아웃", "Sign out")} onClick={() => void logout()} disabled={busy}><ServiceIcon name="logout" /></button></div>
    </aside>
    <div className="workspace-main" ref={workspaceRef} id="workspace-content" tabIndex={-1}>
      <header className="workspace-topbar"><div><span className="breadcrumb">{isStaff ? t("팀 워크스페이스", "Team workspace") : t("나의 서비스", "My service")}</span><span aria-hidden="true"> / </span><strong>{navigation.find(item => item.id === activeView)?.label}</strong></div><div className="topbar-tools"><LanguageSwitcher /><span className="environment-badge"><span className="demo-dot" />{t(" 합성 데이터 · 데모", " Synthetic data · Demo")}</span></div></header>
      {error && <p className="workspace-error" role="alert">{localizeMessage(error)}</p>}
      {isStaff ? staffView === 'handoffs' ? <StaffPanel principalId={session.user.id} /> : <OperationsPanel /> : identity ? <>
        <div hidden={customerView !== 'conversation'}><ConversationPanel identity={identity} /></div>
        <div hidden={customerView !== 'booking'}><BookingPanel identity={identity} /></div>
        <div hidden={customerView !== 'replacement'}><ReplacementPanel identity={identity} /></div>
      </> : <p role="alert">{t("연결된 고객 정보가 없습니다.", "No customer profile is linked to this account.")}</p>}
    </div>
  </div>
}
