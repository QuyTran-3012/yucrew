'use strict';
const fs = require('node:fs/promises');
const path = require('node:path');
const crypto = require('node:crypto');
const { chromium } = require('/opt/playwright');

const cap = value => String(value).slice(0, 500);
const keep = (result, field, value) => { const list = result[field]; if (list.length < 50) list.push(value); else result.dropped[field]++; };
function locator(page, target) {
  if (target.role && typeof target.name === 'string') return page.getByRole(target.role, { name: target.name });
  if (typeof target.label === 'string') return page.getByLabel(target.label);
  if (typeof target.test_id === 'string') return page.getByTestId(target.test_id);
  throw new Error('target_invalid');
}
async function runCase(job, item, index, deadline) {
  const result = { key: cap(item.key), final_path: '', http_status: null, status: 'failed', ready: false, unstable: false, console_errors: [], request_errors: [], axe: [], steps: [], screenshot: null, dropped: { console_errors: 0, request_errors: 0, axe: 0, steps: 0 } };
  let context, browser, page;
  try {
    browser = await chromium.launch({ executablePath: '/opt/google/chrome/chrome', headless: true, args: ['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--force-color-profile=srgb','--font-render-hinting=none'] });
    context = await browser.newContext({ viewport: { width: item.width, height: item.height }, deviceScaleFactor: 1, locale: item.locale, timezoneId: job.timezone, colorScheme: item.theme, reducedMotion: 'reduce', serviceWorkers: 'block', acceptDownloads: false });
    page = await context.newPage();
    page.setDefaultTimeout(Math.max(1, deadline - Date.now()));
    page.setDefaultNavigationTimeout(Math.max(1, deadline - Date.now()));
    // Trạng thái lỗi do cấu hình giả lập: Chrome tự ghi "Failed to load resource", không phải lỗi của trang.
    const simulated = new Set();
    page.on('console', msg => { if (msg.type() === 'error' && !(simulated.has(msg.location().url) && msg.text().startsWith('Failed to load resource:'))) keep(result, 'console_errors', cap(msg.text())); });
    page.on('pageerror', error => keep(result, 'console_errors', cap(error.message)));
    const requestError = (req, code) => { let pathname = '/'; try { pathname = new URL(req.url()).pathname; } catch (_) {} keep(result, 'request_errors', { code: cap(code), method: cap(req.method()), path: cap(pathname) }); };
    page.on('requestfailed', req => requestError(req, req.failure()?.errorText || 'request_failed'));
    page.on('dialog', dialog => dialog.dismiss().catch(() => {}));
    await page.addInitScript(() => { let seed = 0x12345678; Math.random = () => { seed = (1664525 * seed + 1013904223) >>> 0; return seed / 0x100000000; }; });
    await page.route('**/*', async route => {
      const req = route.request(); const url = new URL(req.url());
      if (url.origin !== job.origin) { requestError(req, 'outside_origin'); return route.abort(); }
      const rule = (item.network || []).find(r => r.method.toUpperCase() === req.method().toUpperCase() && new RegExp('^' + r.path.split('*').map(x => x.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('.*') + '$').test(url.pathname));
      if (!rule) return route.continue();
      if (rule.abort) return route.abort();
      if (rule.hang) return new Promise(() => {});
      if (rule.status >= 400) simulated.add(req.url());
      return route.fulfill({ status: rule.status, json: rule.json });
    });
    await page.clock.install({ time: new Date(job.now) });
    const caseDeadline = Math.max(1, deadline - Date.now());
    const response = await page.goto(new URL(item.path, job.origin).href, { waitUntil: 'domcontentloaded', timeout: caseDeadline });
    result.http_status = response ? response.status() : null;
    result.final_path = cap(new URL(page.url()).pathname);
    if (item.expect_path && result.final_path !== item.expect_path) { result.status = 'path_mismatch'; return result; }
    await locator(page, item.ready).waitFor({ state: 'visible', timeout: Math.max(1, deadline - Date.now()) });
    await page.evaluate(() => document.fonts.ready);
    result.ready = true;
    const first = await page.screenshot({ animations: 'disabled' });
    const second = await page.screenshot({ animations: 'disabled' });
    if (!first.equals(second)) { result.unstable = true; result.status = 'capture_unstable'; }
    const name = `${index}.png`; if (Date.now() >= deadline) throw new Error('late'); await fs.writeFile(`/out/${name}`, first, { flag: 'wx' });
    result.screenshot = { file: name, sha256: crypto.createHash('sha256').update(first).digest('hex') };
    await page.addScriptTag({ path: '/opt/axe/axe.min.js' });
    const axe = await page.evaluate(async () => (await axe.run()).violations.map(v => ({ rule: v.id, impact: v.impact, target: v.nodes.map(n => n.target.join(' ')) })));
    for (const finding of axe) { if (result.axe.length < 50) result.axe.push({ rule: cap(finding.rule), impact: cap(finding.impact), target: cap(finding.target.flat().join(' '))  }); else result.dropped.axe++; }
    const stepTimeout = Math.max(1, Math.min(15000, job.step_timeout_ms || 5000));
    for (let i = 0; i < (item.steps || []).length; i++) {
      const step = item.steps[i]; let ok = false;
      try {
        const target = step.target ? locator(page, step.target) : null;
        if (step.type === 'goto') await page.goto(new URL(step.path, job.origin).href);
        else if (step.type === 'click') await target.click({ timeout: stepTimeout });
        else if (step.type === 'fill') await target.fill(step.value, { timeout: stepTimeout });
        else if (step.type === 'press') { await target.press(step.value, { timeout: stepTimeout }); await page.waitForLoadState('domcontentloaded', { timeout: stepTimeout }); }
        else if (step.type === 'expect_text') { const until = Date.now() + stepTimeout; await target.waitFor({ state: 'attached', timeout: stepTimeout }); while (Date.now() < until) { if ((await target.textContent()) === step.value) { ok = true; break; } await new Promise(resolve => setTimeout(resolve, 25)); } if (!ok) throw new Error('text_mismatch'); }
        else if (step.type === 'expect_visible') { await target.waitFor({ state: 'visible', timeout: stepTimeout }); ok = true; }
        else if (step.type === 'expect_hidden') { await target.waitFor({ state: 'hidden', timeout: stepTimeout }); ok = true; }
        else if (step.type === 'expect_path') { await page.waitForURL(url => url.pathname === step.path, { timeout: stepTimeout }); await page.waitForLoadState('domcontentloaded', { timeout: stepTimeout }); ok = true; }
        else throw new Error('step_invalid');
        if (!step.type.startsWith('expect_')) ok = true;
      } catch (_) { ok = false; }
      keep(result, 'steps', { index: i, ok });
    }
    if (result.status !== 'capture_unstable') result.status = result.steps.every(s => s.ok) ? 'ok' : 'step_failed';
  } catch (error) { result.status = error?.name === 'TimeoutError' ? 'timeout' : 'failed'; }
  finally { if (context) await context.close().catch(() => {}); if (browser) await browser.close().catch(() => {}); }
  return result;
}
(async () => {
  const job = JSON.parse(await fs.readFile('/job/job.json', 'utf8'));
  const deadline = Date.now() + Math.min(900000, Math.max(1000, job.deadline_ms || 60000));
  const results = [];
  for (let i = 0; i < job.cases.length; i++) {
    const remaining = deadline - Date.now();
    if (remaining <= 0) { results.push({ key: cap(job.cases[i].key), status: 'timeout' }); continue; }
    const caseDeadline = Date.now() + Math.min(30000, Math.floor(remaining / (job.cases.length - i)));
    let timer;
    const expired = new Promise(resolve => { timer = setTimeout(() => resolve({ key: cap(job.cases[i].key), status: 'timeout' }), caseDeadline - Date.now()); });
    results.push(await Promise.race([runCase(job, job.cases[i], i, caseDeadline), expired]));
    clearTimeout(timer);
  }
  // Ca hết giờ có thể đã kịp ghi ảnh; ảnh không có trong kết quả thì bỏ.
  for (let i = 0; i < results.length; i++) if (!results[i].screenshot) await fs.rm(`/out/${i}.png`, { force: true });
  await fs.writeFile('/out/result.json', JSON.stringify(results));
  process.exit(0);
})().catch(() => process.exitCode = 1);
