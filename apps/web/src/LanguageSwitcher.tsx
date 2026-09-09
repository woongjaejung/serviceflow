import { setLocale, t, useLocale } from './i18n'

export default function LanguageSwitcher() {
  const locale = useLocale()
  return <div className="language-switcher" role="group" aria-label={t('표시 언어', 'Display language')}>
    <button type="button" lang="en" aria-pressed={locale === 'en'} onClick={() => setLocale('en')}>English</button>
    <button type="button" lang="ko" aria-pressed={locale === 'ko'} onClick={() => setLocale('ko')}>한국어</button>
  </div>
}
