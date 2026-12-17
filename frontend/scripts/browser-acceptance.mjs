import assert from 'node:assert/strict'
import { chromium } from 'playwright-core'

const baseURL = process.env.SIRIUS_SITE_URL || 'http://127.0.0.1:5173'
const browser = await chromium.launch({
  channel: 'chrome', headless: true,
  ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {}),
})
try {
  const page = await browser.newPage({ baseURL })
  page.setDefaultTimeout(120_000)
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  page.on('response', response => {
    if (response.url().startsWith(baseURL + '/api/') && response.status() >= 400)
      errors.push(response.status() + ' ' + new URL(response.url()).pathname)
  })
  const summary = page.waitForResponse(r => r.url().endsWith('/dashboard/summary'))
  await page.goto('/')
  const dashboard = await (await summary).json()
  const metric = page.getByRole('button', { name: /Eligible NSE companies/ }).locator('strong')
  await metric.getByText(String(dashboard.counts.eligible_nse_companies), { exact: true }).waitFor()
  console.log('Dashboard', dashboard.counts.eligible_nse_companies, dashboard.counts.latest_completed_session)

  for (const name of ['Screener', 'Detection Review', 'Fundamental Evaluation', 'Data Centre']) {
    await page.locator('aside button').filter({ hasText: name }).click()
    await page.getByRole('heading', { name, exact: true, level: 1 }).waitFor()
    await page.waitForLoadState('networkidle', { timeout: 180_000 })
    assert.equal(await page.locator('[role="alert"]:visible').count(), 0, name)
    assert.ok(!(await page.locator('main').innerText()).includes('[object Object]'), name)
    console.log(name)
  }
  const symbol = process.env.SIRIUS_TEST_SYMBOL || 'GESHIP'
  await page.getByRole('searchbox', { name: 'Search eligible companies' }).fill(symbol)
  const row = page.getByRole('row').filter({ hasText: symbol }).filter({ has: page.getByRole('button', { name: /Research/ }) }).first()
  await row.getByRole('button', { name: /Research/ }).click()
  await page.getByRole('heading', { name: 'Company Research', exact: true }).waitFor()
  await page.waitForLoadState('networkidle', { timeout: 180_000 })
  for (const tab of ['Technical Setup', 'Financials', 'Ownership', 'Documents & Calls', 'Announcements', 'Overview']) {
    await page.getByRole('navigation', { name: 'Company research sections' }).getByRole('button', { name: tab }).click()
    await page.waitForLoadState('networkidle', { timeout: 180_000 })
    assert.equal(await page.locator('[role="alert"]:visible').count(), 0, tab)
    if (tab === 'Financials') await page.getByRole('columnheader', { name: 'Measure', exact: true }).first().waitFor()
    if (tab === 'Ownership') await page.getByRole('columnheader', { name: 'Category', exact: true }).waitFor()
    console.log(symbol, tab)
  }
  assert.deepEqual(errors, [])
} finally {
  await browser.close()
}
