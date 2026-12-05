// Records the README demo walkthrough (docs/assets/demo-walkthrough.mp4 and .gif).
// It drives the real local UI with Playwright and uses only the fake model and synthetic data.
// Start the stack first (README "Run locally"), with SERVICEFLOW_LLM_MODE=fake for every process:
// API on :8000 with SERVICEFLOW_SYNTHETIC_AUTH=true SERVICEFLOW_OIDC_ENABLED=false, web dev server
// on 127.0.0.1:5173, shipping simulator on :8010 and the worker. Install the browser once with
// `npm --prefix apps/web exec -- playwright install chromium`, then from the repository root run:
//   node ops/demo/record_demo.mjs
// The script refuses to send a message unless the API reports fake mode. It creates one new
// synthetic replacement request and one handoff for the first demo account without replacements.
// ffmpeg must be on PATH; the raw .webm stays in a temporary directory.

import { execFileSync } from 'node:child_process'
import { mkdtempSync, readdirSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../..', import.meta.url))
const require = createRequire(join(root, 'apps/web/package.json'))
const { chromium } = require('playwright')

const baseURL = process.env.DEMO_BASE_URL ?? 'http://127.0.0.1:5173'
const message = 'Please ship a replacement filter to my home.'
const viewport = { width: 1280, height: 800 }
const rawDir = mkdtempSync(join(tmpdir(), 'serviceflow-demo-'))
const mp4 = join(root, 'docs/assets/demo-walkthrough.mp4')
const gif = join(root, 'docs/assets/demo-walkthrough.gif')

const browser = await chromium.launch()
const context = await browser.newContext({
  baseURL,
  viewport,
  deviceScaleFactor: 1,
  recordVideo: { dir: rawDir, size: viewport },
  storageState: { cookies: [], origins: [{ origin: baseURL, localStorage: [{ name: 'serviceflow.locale', value: 'en' }] }] },
})
const page = await context.newPage()
const started = Date.now()
const marks = []
const mark = (label) => { marks.push([label, (Date.now() - started) / 1000]); console.log(`${((Date.now() - started) / 1000).toFixed(1)}s ${label}`) }
const pause = (ms) => page.waitForTimeout(ms)

async function caption(text) {
  await page.evaluate((value) => {
    let box = document.getElementById('demo-caption')
    if (!box) {
      box = document.createElement('div')
      box.id = 'demo-caption'
      Object.assign(box.style, {
        position: 'fixed', left: '50%', bottom: '28px', transform: 'translateX(-50%)', zIndex: '99999',
        maxWidth: '980px', padding: '12px 22px', borderRadius: '12px', background: 'rgba(20, 32, 28, 0.92)',
        color: '#ffffff', font: '600 20px/1.35 system-ui, -apple-system, "Segoe UI", sans-serif',
        textAlign: 'center', boxShadow: '0 6px 24px rgba(0, 0, 0, 0.25)', pointerEvents: 'none',
      })
      document.body.appendChild(box)
    }
    box.textContent = value
    box.style.display = value ? 'block' : 'none'
  }, text)
}

async function reveal(locator, block = 'center') {
  await locator.evaluate((element, where) => element.scrollIntoView({ behavior: 'smooth', block: where }), block)
  await pause(800)
}

// Pick the first synthetic account with no replacement yet, and stop unless the model is fake.
const accounts = await (await page.request.get('/api/demo/accounts')).json()
let index = -1
for (let i = 0; i < accounts.length; i++) {
  const rows = await (await page.request.get('/api/replacements', { headers: { Authorization: `Bearer ${accounts[i].token}` } })).json()
  if (rows.length === 0) { index = i; break }
}
if (index < 0) throw new Error('No synthetic account without a replacement is left; reseed a fresh local database.')
const headers = { Authorization: `Bearer ${accounts[index].token}` }
const status = await (await page.request.get('/api/llm/status', { headers })).json()
if (status.mode !== 'fake') throw new Error('Refusing to record: the API must run with SERVICEFLOW_LLM_MODE=fake.')

await page.goto('/')
await page.getByRole('heading', { name: 'How can we help?' }).waitFor()
await page.getByLabel('Select support account').selectOption(String(index))
await pause(600)
mark('start')
await caption('Customer workspace, English interface, synthetic account')
await pause(3200)

await page.getByRole('button', { name: 'New conversation', exact: true }).click()
const input = page.getByLabel('Support message')
await input.waitFor()
await reveal(input)
await caption('The customer asks for a replacement part')
await input.click()
await input.pressSequentially(message, { delay: 75 })
await pause(1200)
await page.getByRole('button', { name: 'Send', exact: true }).click()
mark('sent')
const confirm = page.getByRole('button', { name: 'Confirm replacement in conversation', exact: true })
await confirm.waitFor()
await pause(500)
await reveal(page.locator('.turns-list'), 'start')
await caption('The model proposes a replacement; nothing is saved yet (reply text is stored in Korean)')
await pause(3600)
await reveal(page.getByRole('heading', { name: 'Review the part and delivery address' }))
mark('proposal')
await caption('Review before saving: no inventory reserved, no request queued')
await pause(3800)

await caption('Customer confirms')
await pause(1800)
const accepted = page.waitForResponse((r) => r.url().endsWith('/confirm') && r.request().method() === 'POST')
await confirm.click()
const queued = await (await accepted).json()
mark('confirmed')
await reveal(page.getByRole('region', { name: 'Latest request result' }))
await caption('Saved: the request is queued for the worker')
await pause(3200)
for (let i = 0; i < 30; i++) {
  const row = await (await page.request.get(`/api/actions/${queued.id}`, { headers })).json()
  if (row.status === 'SUCCEEDED') break
  await pause(500)
}
await page.getByRole('button', { name: 'Refresh', exact: true }).click()
const done = page.getByRole('region', { name: 'Latest request result' }).getByText('Demo delivery request completed', { exact: true })
await done.waitFor()
await reveal(page.getByRole('region', { name: 'Latest request result' }))
mark('completed')
await caption('Completed by the local shipping simulator, no real shipment')
await pause(3600)

const replacementAccount = page.getByLabel('Select synthetic replacement account')
await replacementAccount.selectOption(String(index))
const statusList = page.getByRole('list', { name: 'Replacement status list' })
await statusList.getByText('Demo delivery request completed').waitFor()
await reveal(page.getByRole('heading', { name: 'Replacement status list' }), 'start')
mark('status-list')
await caption('The saved replacement record, as the parts panel lists it')
await pause(3200)

await caption('')
await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'smooth' }))
await pause(1100)
await caption('Bilingual interface: switch to Korean and back')
await pause(600)
await page.getByRole('button', { name: '한국어', exact: true }).click()
mark('korean')
await pause(2800)
await page.getByRole('button', { name: 'English', exact: true }).click()
mark('english')
await pause(1500)

const handoff = page.getByRole('button', { name: 'Hand off to staff', exact: true })
await reveal(handoff)
await caption('The customer asks for a person')
await pause(1800)
await handoff.click()
const paused = page.getByText('The handoff request was saved and AI support is paused.', { exact: false })
await paused.waitFor()
await reveal(paused)
mark('handoff')
await caption('Handoff saved; AI replies pause until staff resolve it')
await pause(3800)
mark('end')

await context.close()
await browser.close()

const raw = join(rawDir, readdirSync(rawDir).find((name) => name.endsWith('.webm')))
// Playwright starts recording when the page opens; trim the initial page load.
const startAt = Math.max(0, marks.find(([label]) => label === 'start')[1] - 0.3)
const length = marks.find(([label]) => label === 'end')[1] - startAt + 0.2
console.log(`raw video ${raw}; trim ${startAt.toFixed(2)}s, length ${length.toFixed(2)}s`)
for (const [label, at] of marks) console.log(`  ${(at - startAt).toFixed(1)}s ${label}`)
const ff = (args) => execFileSync('ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', ...args], { stdio: 'inherit' })
ff(['-ss', startAt.toFixed(2), '-t', length.toFixed(2), '-i', raw, '-vf', 'fps=30,scale=1280:-2:flags=lanczos',
  '-c:v', 'libx264', '-preset', 'slow', '-crf', '26', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', '-an', mp4])
ff(['-i', mp4, '-vf', 'fps=8,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle', gif])
console.log(`wrote ${mp4} and ${gif}`)
