const fs = require('node:fs');
const assert = require('node:assert/strict');
const {chromium} = require('playwright');

(async () => {
  const reportPath = process.argv[2];
  assert.ok(reportPath, 'Usage: node tests/ui_export_report.cjs <report.html>');
  const html = fs.readFileSync(reportPath, 'utf8');
  const browser = await chromium.launch({headless: true, channel: 'chrome'});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [], requests = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => requests.push(request.url()));
    await page.setContent(html);
    const cards = page.locator('[data-case-detail]');
    const visibleCards = page.locator('[data-case-detail]:visible');
    const total = await cards.count();
    assert.ok(total > 0, 'Use a report with saved case results');
    assert.ok(await page.locator('.kpis .card').count() > 0);
    const first = cards.first();
    const caseId = await first.locator('.case-id').textContent();
    const verdict = await first.getAttribute('data-verdict');
    await page.locator('#status').selectOption(verdict);
    assert.equal(await first.isVisible(), true);
    assert.ok((await visibleCards.evaluateAll(items => items.map(item => item.dataset.verdict))).every(value => value === verdict));
    await page.locator('#reset').click();
    assert.equal(await visibleCards.count(), total);
    await page.locator('#search').fill(caseId);
    assert.equal(await first.isVisible(), true);
    await page.locator('#search').fill('不存在的题目');
    assert.equal(await visibleCards.count(), 0);
    assert.equal(await page.locator('#filter-empty').isVisible(), true);
    await page.locator('#reset').click();
    await page.locator('#expand').click();
    assert.equal(await page.locator('details:not([open])').count(), 0);
    const firstCommand = page.locator('.proc-command').first();
    if (await firstCommand.count()) {
      await firstCommand.locator('summary').click();
      assert.equal(await firstCommand.locator('pre').isVisible(), false);
      await firstCommand.locator('summary').click();
      assert.equal(await firstCommand.locator('pre').isVisible(), true);
    }
    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({width, height: 1000});
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `overflow at ${width}`);
    }
    await page.locator('#collapse').click();
    assert.equal(await page.locator('details[open]').count(), 0);
    await page.setViewportSize({width: 1440, height: 1000});
    await page.locator('#search').fill('不存在的题目');
    await page.evaluate(() => window.dispatchEvent(new Event('beforeprint')));
    assert.equal(await visibleCards.count(), total);
    assert.equal(await page.locator('details:not([open])').count(), 0);
    await page.emulateMedia({media: 'print'});
    assert.equal(await page.locator('#filter-empty').isVisible(), false);
    const pdf = await page.pdf({printBackground: true, preferCSSPageSize: true});
    assert.equal(pdf.subarray(0, 5).toString(), '%PDF-');
    await page.evaluate(() => window.dispatchEvent(new Event('afterprint')));
    assert.equal(await first.evaluate(card => card.hidden), true);
    assert.equal(await page.locator('details[open]').count(), 0);
    assert.deepEqual(errors, []);
    assert.deepEqual(requests, []);
    console.log('PASS: actual export, offline dependencies, evidence tables, filters/reset, desktop/tablet/mobile, full-report printing and state restoration');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exit(1); });
