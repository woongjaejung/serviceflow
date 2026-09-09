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
      if (!response.ok) throw new Error('로그인 상태를 확인하지 못했습니다.')
      const info = await response.json() as SessionInfo
      if (cancelled) return
      setCsrfToken(info.csrf_token ?? null)
      if (info.user?.role === 'customer' && info.user.customer_id) {
        setIdentity({ subject: info.user.subject, token: SESSION_CREDENTIAL, tenant_id: info.user.tenant_id, customer_id: info.user.customer_id, customer_name: info.user.display_name, tenant_name: '내 조직' })
      }
      setSession(info)
    }).catch(() => { if (!cancelled) setError('로그인 상태를 확인하지 못했습니다. 서버를 확인한 뒤 새로고침해 주세요.') })
    return () => { cancelled = true }
  }, [])

  async function logout() {
    setBusy(true)
    setError('')
    try {
      const response = await apiFetch('/api/auth/logout', { method: 'POST' })
      if (!response.ok) throw new Error('로그아웃 실패')
      setCsrfToken(null)
      window.location.assign('/')
    } catch { setError('로그아웃 결과를 확인하지 못했습니다. 다시 시도해 주세요.'); setBusy(false) }
  }

  if (session?.mode === 'synthetic') return <App />
  if (!session?.authenticated || !session.user) return <main className="login-page">
    <section className="login-story" aria-labelledby="login-title">
      <a href="/" className="brand"><span className="brand-mark"><ServiceIcon name="spark" /></span>serviceflow<span className="brand-period">.</span></a>
      <div className="login-copy"><p className="eyebrow">LESS FRICTION. MORE CARE.</p><h1 id="login-title">일상의 불편을,<br /><em>가볍게.</em></h1><p>궁금한 순간부터 해결되는 순간까지.<br />나의 제품을 위한 상담과 예약을 한곳에서.</p></div>
      <div className="care-orbit" aria-hidden="true"><div className="orbit-ring ring-one" /><div className="orbit-ring ring-two" /><div className="orbit-center"><ServiceIcon name="spark" /></div><div className="orbit-label orbit-chat"><ServiceIcon name="chat" /> 편하게 묻고</div><div className="orbit-label orbit-calendar"><ServiceIcon name="calendar" /> 간편하게 예약하고</div><div className="orbit-label orbit-check"><ServiceIcon name="check" /> 끝까지 확인하고</div></div>
      <p className="login-footnote">Thoughtful service, from start to finish.</p>
    </section>
    <section className="login-entry" aria-labelledby="welcome-title"><div className="login-card">
      <span className="entry-symbol"><ServiceIcon name="arrow" /></span><p className="section-label">YOUR SERVICE SPACE</p><h2 id="welcome-title">다시 만나 반가워요.</h2><p className="lede">로그인하고 나의 상담을 이어가세요.<br />상담원은 담당 업무 공간으로 연결됩니다.</p>
      {error && <p className="message error-copy" role="alert">{error}</p>}
      {!session && !error && <p role="status">로그인 상태를 확인하고 있습니다.</p>}
      {session?.mode === 'oidc' && <a className="save-button login-link" href="/api/auth/login">로그인 <ServiceIcon name="arrow" /></a>}
      {session?.mode === 'disabled' && <p>로그인 서비스가 아직 설정되지 않았습니다.</p>}
      <div className="login-disclosure"><span className="demo-dot" /><p><strong>직접 경험하는 서비스 데모</strong><br />제품과 배송 정보는 합성 자료입니다.<br />실제 방문이나 배송은 이루어지지 않습니다.</p></div>
    </div><span className="login-copyright">SERVICEFLOW / LOCAL DEMO</span></section>
  </main>

  const isStaff = session.user.role === 'agent'
  const navigation: { id: string; label: string; detail: string; icon: ServiceIconName }[] = isStaff
    ? [{ id: 'handoffs', label: '상담 인계', detail: '고객과 이어지는 업무', icon: 'chat' }, { id: 'operations', label: '운영 현황', detail: '처리 상태와 품질 평가', icon: 'chart' }]
    : [{ id: 'conversation', label: '대화형 상담', detail: '무엇이든 편하게 물어보세요', icon: 'chat' }, { id: 'booking', label: '방문 예약', detail: '나에게 맞는 시간 선택', icon: 'calendar' }, { id: 'replacement', label: '부품 교체', detail: '필요한 부품과 접수 확인', icon: 'package' }]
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
    <a className="skip-link" href="#workspace-content">본문으로 이동</a>
    <aside className="workspace-sidebar">
      <a href="/" className="brand" aria-label="ServiceFlow 첫 화면"><span className="brand-mark"><ServiceIcon name="spark" /></span>serviceflow<span className="brand-period">.</span></a>
      <div className="sidebar-section"><p className="eyebrow">{isStaff ? 'TEAM WORKSPACE' : 'MY SERVICE SPACE'}</p><nav aria-label={isStaff ? '상담원 메뉴' : '고객 메뉴'}>{navigation.map(item => <button type="button" key={item.id} className="workspace-nav-item" aria-label={item.label} aria-current={activeView === item.id ? 'page' : undefined} onClick={() => navigate(item.id)}><ServiceIcon name={item.icon} /><span><strong>{item.label}</strong><small>{item.detail}</small></span>{activeView === item.id && <span className="nav-active-dot" />}</button>)}</nav></div>
      <div className="sidebar-note"><span className="demo-badge">INTERACTIVE DEMO</span><h2>작은 질문에서<br />완료의 순간까지.</h2><p>합성 데이터로 경험하는<br />나만의 서비스 공간입니다.</p><ServiceIcon name="spark" /></div>
      <div className="sidebar-profile"><span className="profile-avatar">{session.user.display_name.slice(0, 1).toUpperCase()}</span><div><strong>{session.user.display_name}</strong><small>{isStaff ? '상담원' : '고객'}으로 로그인됨</small></div><button type="button" className="logout-button" aria-label={busy ? '로그아웃 중…' : '로그아웃'} title="로그아웃" onClick={() => void logout()} disabled={busy}><ServiceIcon name="logout" /></button></div>
    </aside>
    <div className="workspace-main" ref={workspaceRef} id="workspace-content" tabIndex={-1}>
      <header className="workspace-topbar"><div><span className="breadcrumb">{isStaff ? '팀 워크스페이스' : '나의 서비스'}</span><span aria-hidden="true"> / </span><strong>{navigation.find(item => item.id === activeView)?.label}</strong></div><span className="environment-badge"><span className="demo-dot" /> 합성 데이터 · 데모</span></header>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {isStaff ? staffView === 'handoffs' ? <StaffPanel principalId={session.user.id} /> : <OperationsPanel /> : identity ? <>
        <div hidden={customerView !== 'conversation'}><ConversationPanel identity={identity} /></div>
        <div hidden={customerView !== 'booking'}><BookingPanel identity={identity} /></div>
        <div hidden={customerView !== 'replacement'}><ReplacementPanel identity={identity} /></div>
      </> : <p role="alert">연결된 고객 정보가 없습니다.</p>}
    </div>
  </div>
}
