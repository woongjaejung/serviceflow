export type ServiceIconName = 'chat' | 'calendar' | 'package' | 'chart' | 'arrow' | 'logout' | 'spark' | 'check'

const paths: Record<ServiceIconName, string> = {
  chat: 'M21 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-2 2v-9.5A8.5 8.5 0 0 1 10.5 4h2a8.5 8.5 0 0 1 8.5 7.5ZM7 10h9M7 14h5',
  calendar: 'M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM7 2v6M17 2v6M3 11h18M8 15h2M14 15h2',
  package: 'm12 2 9 5v10l-9 5-9-5V7l9-5ZM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5V14',
  chart: 'M4 3v18h17M8 16v-4M13 16V8M18 16V5',
  arrow: 'M5 12h14M13 6l6 6-6 6',
  logout: 'M9 4H4v16h5M10 12h11M16 7l5 5-5 5',
  spark: 'm12 3 2.6 6.4L21 12l-6.4 2.6L12 21l-2.6-6.4L3 12l6.4-2.6L12 3Z',
  check: 'm5 12 4 4L19 6',
}

export default function ServiceIcon({ name, className = '' }: { name: ServiceIconName; className?: string }) {
  return <svg className={`service-icon ${className}`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>
}
