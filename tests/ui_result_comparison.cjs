const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');

(async () => {
  const browser = await chromium.launch({headless: true, channel: 'chrome'});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const css = fs.readFileSync(path.resolve('evaluator/static/styles.css'), 'utf8');
    await page.setContent(`<html lang="zh-CN"><head><style>${css}</style></head><body><div class="page" data-page="case"><div class="card"><div id="comparison"></div></div></div></body></html>`);
    // 零构建原生 ES Module：用页面内 blob/import map 方式加载 diff 模块（其依赖 api.js / copy.js）。
    const read = rel => fs.readFileSync(path.resolve('evaluator/static/js', rel), 'utf8');
    const apiSrc = read('api.js'), copySrc = read('copy.js'), diffSrc = read('components/diff.js');
    await page.evaluate(({apiSrc, copySrc, diffSrc}) => new Promise((resolve, reject) => {
      const apiUrl = URL.createObjectURL(new Blob([apiSrc], {type: 'text/javascript'}));
      const copyUrl = URL.createObjectURL(new Blob([copySrc], {type: 'text/javascript'}));
      const diffPatched = diffSrc.replace(/"\.\.\/api\.js"/g, JSON.stringify(apiUrl)).replace(/"\.\.\/copy\.js"/g, JSON.stringify(copyUrl));
      const diffUrl = URL.createObjectURL(new Blob([diffPatched], {type: 'text/javascript'}));
      import(diffUrl).then(mod => {
        window.__diff = mod;
        window.dimensionLabels = mod.dimensionLabels;
        window.renderLlmDiff = mod.renderLlmDiff;
        window.bindLlmDiff = mod.bindLlmDiff;
        resolve();
      }).catch(reject);
    }), {apiSrc, copySrc, diffSrc});
    await page.evaluate(() => {
      const reason = '核验期间、统计范围与查询条件一致，完整内容应换行展示，不应被省略号截断。'.repeat(3);
      const dimensions = Object.fromEntries(Object.keys(dimensionLabels).map(key => [key, {status: key === 'numeric_accuracy' ? 'MISMATCH' : 'MATCH', reason}]));
      const differences = [
        {type: 'WRONG_VALUE', severity: 'ERROR', coordinate: {月份: '202601'}, field: '供水量', agent_value: '1,730,758', sql_value: '2515137', normalized_agent_value: 1730758, normalized_sql_value: 2515137, explanation: '回答值偏低', evidence: '<script>unsafe</script>'},
        {type: 'WRONG_VALUE', severity: 'ERROR', field: '产销差量', agent_value: 10, sql_value: -10, normalized_agent_value: 10, normalized_sql_value: -10},
        {type: 'WRONG_VALUE', severity: 'ERROR', field: '零基准', agent_value: 1, sql_value: 0, normalized_agent_value: 1, normalized_sql_value: 0},
        {type: 'UNIT_MISMATCH', severity: 'ERROR', field: '单位', agent_value: '1 万吨', sql_value: 10000},
      ];
      window.fixture = {evaluation: {overall_verdict: 'UNQUALIFIED', confidence: .95, summary: reason, dimensions, differences}};
      const panel = document.getElementById('comparison');
      panel.innerHTML = renderLlmDiff(window.fixture, {});
      bindLlmDiff(panel);
    });
    assert.equal(await page.locator('.llm-dim-cell').count(), 7);
    assert.match(await page.locator('.llm-check-count').textContent(), /6 \/ 7/);
    const first = page.locator('tbody tr').first();
    assert.equal(await first.locator('td').nth(4).textContent(), '2,515,137');
    assert.equal(await first.locator('td').nth(5).textContent(), '-784,379');
    assert.equal(await first.locator('td').nth(6).textContent(), '-31.2%');
    assert.equal(await page.locator('tbody tr').nth(1).locator('td').nth(6).textContent(), '+200.0%');
    assert.equal(await page.locator('tbody tr').nth(2).locator('td').nth(6).textContent(), '—');
    assert.equal(await page.locator('tbody tr').nth(3).locator('td').nth(5).textContent(), '—');
    assert.equal(await page.locator('.llm-evidence script').count(), 0);
    await page.locator('.llm-evidence summary').click();
    assert.equal(await page.locator('.llm-evidence p').textContent(), '<script>unsafe</script>');
    await page.locator('[data-diff-dimension="numeric_accuracy"]').click();
    assert.equal(await page.locator('tbody tr:visible').count(), 3);
    await page.locator('[data-diff-dimension="period"]').click();
    assert.equal(await page.locator('tbody tr:visible').count(), 0);
    assert.equal(await page.locator('[data-diff-empty]').isVisible(), true);
    await page.locator('[data-diff-reset]').click();
    assert.equal(await page.locator('tbody tr:visible').count(), 4);
    await page.locator('[data-diff-sort]').selectOption('ratio');
    assert.equal(await page.locator('tbody tr').first().locator('td').nth(2).textContent(), '产销差量');
    await page.locator('[data-diff-sort]').selectOption('original');
    assert.equal(await page.locator('tbody tr').first().locator('td').nth(2).textContent(), '供水量');
    await page.locator('[data-diff-dimension="period"]').click();
    assert.equal(await page.locator('.llm-dim-note').isVisible(), true);
    assert.equal(await page.locator('.llm-dim-note').textContent(), await page.evaluate(() => '期间：' + window.fixture.evaluation.summary));
    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({width, height: 1000});
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `overflow at ${width}`);
      assert.equal(await page.locator('.llm-dim-note').first().evaluate(el => getComputedStyle(el).whiteSpace), 'pre-wrap');
    }
    await page.evaluate(() => {
      const panel = document.getElementById('comparison');
      panel.innerHTML = renderLlmDiff({evaluation: {overall_verdict: 'QUALIFIED', dimensions: {}, differences: []}}, {});
      bindLlmDiff(panel);
    });
    assert.match(await page.locator('[data-diff-empty]').textContent(), /未发现差异/);
    assert.equal(await page.evaluate(() => renderLlmDiff(null, {}).includes('尚无评估结果')), true);
    // 批次概览「结果」列：用真实 renderCaseTable 渲染，结论徽章与“已改判”标记必须横向并排、不重叠、不竖排折行。
    await page.setViewportSize({width: 1440, height: 1000});
    await page.setContent(`<html lang="zh-CN"><head><style>${css}</style></head><body><div class="page" data-page="run"><div class="card"><div class="filters"><input id="q"><select id="status"><option value=""></option></select><select id="result-type"><option value=""></option></select></div><span id="case-count"></span><div id="case-table"></div></div></div></body></html>`);
    const runSrc = read('pages/run.js'), stateSrc = read('state.js');
    await page.evaluate(({runSrc, stateSrc, apiSrc, copySrc, diffSrc}) => new Promise((resolve, reject) => {
      const blob = src => URL.createObjectURL(new Blob([src], {type: 'text/javascript'}));
      const apiUrl = blob(apiSrc), copyUrl = blob(copySrc);
      const diffSrcPatched = diffSrc
        .replace(/from "\.\.\/api\.js"/g, `from ${JSON.stringify(apiUrl)}`)
        .replace(/from "\.\.\/copy\.js"/g, `from ${JSON.stringify(copyUrl)}`);
      const diffUrl = blob(diffSrcPatched), stateUrl = blob(stateSrc);
      const patched = runSrc
        .replace(/from "\.\.\/api\.js"/g, `from ${JSON.stringify(apiUrl)}`)
        .replace(/from "\.\.\/copy\.js"/g, `from ${JSON.stringify(copyUrl)}`)
        .replace(/from "\.\.\/components\/diff\.js"/g, `from ${JSON.stringify(diffUrl)}`)
        .replace(/from "\.\.\/state\.js"/g, `from ${JSON.stringify(stateUrl)}`);
      import(blob(patched)).then(mod => {
        window.__run = mod;
        const cases = [
          {case_id: 'CX01', auto_verdict: 'PARTIAL', manual_verdict: 'UNQUALIFIED', final_verdict: 'UNQUALIFIED', question: '问题一', primary_issue_code: 'WRONG_VALUE'},
          {case_id: 'CX02', auto_verdict: 'UNQUALIFIED', manual_verdict: 'PARTIAL', final_verdict: 'PARTIAL', question: '问题二', primary_issue_code: 'WRONG_VALUE'},
          {case_id: 'CX03', final_verdict: 'UNQUALIFIED', question: '问题三', primary_issue_code: 'WRONG_VALUE'},
        ];
        window.fetch = async () => new Response(JSON.stringify({cases}), {status: 200, headers: {'Content-Type': 'application/json'}});
        mod.renderCaseTable('R1', false, 'COMPLETED').then(() => resolve()).catch(reject);
      }).catch(reject);
    }), {runSrc, stateSrc, apiSrc, copySrc, diffSrc});
    assert.equal(await page.locator('.verdict-stamp').count(), 2);
    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({width, height: 1000});
      const cells = await page.locator('.result-cell:has(.verdict-stamp)').evaluateAll(nodes => nodes.map(node => {
        const stampEl = node.querySelector('.verdict-stamp');
        const stamp = stampEl.getBoundingClientRect();
        const tag = node.querySelector('.result-tag').getBoundingClientRect();
        return {stamp, tag, transform: getComputedStyle(stampEl).transform};
      }));
      for (const box of cells) {
        const apart = box.stamp.right <= box.tag.left || box.tag.right <= box.stamp.left || box.stamp.bottom <= box.tag.top || box.tag.bottom <= box.stamp.top;
        assert.equal(apart, true, `stamp overlaps tag at ${width}`);
        assert.equal(box.transform, 'none', `stamp must not rotate at ${width}`);
        assert.ok(box.stamp.bottom > box.tag.top && box.stamp.top < box.tag.bottom, `stamp stays on the badge line at ${width}`);
        assert.ok(box.stamp.right <= box.tag.left, `stamp sits to the left of the tag at ${width}`);
      }
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `overflow at ${width}`);
    }
    // 双智能体对比表同样使用结果列：长标签（智能体 A 胜）与“已改判”也必须同行并排。
    await page.setViewportSize({width: 1440, height: 1000});
    await page.evaluate(() => new Promise(resolve => {
      const cases = [{case_id: 'CX01', auto_verdict: 'B_WIN', manual_verdict: 'A_WIN', final_verdict: 'A_WIN', question: '问题一', consistency: 'CONSISTENT', primary_issue_code: 'WRONG_VALUE'}];
      window.fetch = async () => new Response(JSON.stringify({cases}), {status: 200, headers: {'Content-Type': 'application/json'}});
      window.__run.renderCaseTable('R1', true, 'COMPLETED').then(resolve);
    }));
    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({width, height: 1000});
      const cells = await page.locator('.result-cell:has(.verdict-stamp)').evaluateAll(nodes => nodes.map(node => {
        const stampEl = node.querySelector('.verdict-stamp');
        const stamp = stampEl.getBoundingClientRect();
        const tag = node.querySelector('.result-tag').getBoundingClientRect();
        return {stamp, tag};
      }));
      assert.equal(cells.length, 1);
      for (const box of cells) {
        const apart = box.stamp.right <= box.tag.left || box.tag.right <= box.stamp.left || box.stamp.bottom <= box.tag.top || box.tag.bottom <= box.stamp.top;
        assert.equal(apart, true, `dual stamp overlaps tag at ${width}`);
        assert.ok(box.stamp.right <= box.tag.left, `dual stamp sits to the left of the tag at ${width}`);
        assert.ok(box.stamp.bottom > box.tag.top && box.stamp.top < box.tag.bottom, `dual stamp stays on the badge line at ${width}`);
      }
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `dual overflow at ${width}`);
    }
    assert.deepEqual(errors, []);
    console.log('PASS: result summary, full reasons, numeric differences, evidence escaping, filters, sorting, empty states and desktop/tablet/mobile overflow');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exit(1); });
