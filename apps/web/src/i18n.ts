import { useSyncExternalStore } from 'react'

export type Locale = 'en' | 'ko'
export const LOCALE_STORAGE_KEY = 'serviceflow.locale'
function readLocale(): Locale {
  try { return localStorage.getItem(LOCALE_STORAGE_KEY) === 'ko' ? 'ko' : 'en' }
  catch { return 'en' }
}
let locale: Locale = readLocale()
const listeners = new Set<() => void>()
const messages = new Map<string, { ko: string; en: string }>()
export const getLocale = () => locale
export const dateLocale = () => locale === 'ko' ? 'ko-KR' : 'en-US'
function updateDocument() {
  document.documentElement.lang = locale
  document.title = locale === 'ko' ? 'ServiceFlow · 서비스 예약' : 'ServiceFlow · Customer care'
}
updateDocument()
export function setLocale(next: Locale) {
  if (next !== 'en' && next !== 'ko') return
  locale = next
  try { localStorage.setItem(LOCALE_STORAGE_KEY, next) } catch { /* Selection still works without storage. */ }
  updateDocument()
  listeners.forEach(listener => listener())
}
function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}
export function useLocale() { return useSyncExternalStore(subscribe, getLocale, () => 'en' as const) }
window.addEventListener('storage', event => {
  if (event.key !== LOCALE_STORAGE_KEY && event.key !== null) return
  locale = readLocale()
  updateDocument()
  listeners.forEach(listener => listener())
})
export function t(ko: string, en: string) {
  // Keep UI messages already in state readable after switching languages.
  const pair = { ko, en }
  messages.set(ko, pair)
  messages.set(en, pair)
  return pair[locale]
}
/** Only for application-authored UI messages, never customer or model content. */
export function localizeMessage(value: string) {
  return messages.get(value)?.[locale] ?? value
}
