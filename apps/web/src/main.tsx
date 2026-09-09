import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import AuthBoundary from './AuthBoundary'
import './styles.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <AuthBoundary />
  </StrictMode>,
)
