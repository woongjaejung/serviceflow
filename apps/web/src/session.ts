// Session credentials stay in HttpOnly cookies. This marker is never sent as a bearer token.
export const SESSION_CREDENTIAL = 'cookie-session'
export type CustomerIdentity = { subject: string; token: string; tenant_id: string; customer_id: string; customer_name: string; tenant_name: string }
let csrfToken: string | null = null
export function setCsrfToken(value: string | null) { csrfToken = value }
export function apiFetch(url: string, init?: RequestInit) {
  const headers = new Headers(init?.headers)
  if (headers.get('Authorization') === `Bearer ${SESSION_CREDENTIAL}`) headers.delete('Authorization')
  if (csrfToken && !['GET', 'HEAD', 'OPTIONS'].includes((init?.method ?? 'GET').toUpperCase())) headers.set('X-CSRF-Token', csrfToken)
  return fetch(url, { ...init, headers, credentials: 'same-origin' })
}
