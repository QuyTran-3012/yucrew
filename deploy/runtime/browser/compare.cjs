'use strict';
const fs = require('node:fs');
const { chromium } = require('/opt/playwright');
(async () => {
  const input = JSON.parse(fs.readFileSync(0, 'utf8'));
  const browser = await chromium.launch({ executablePath: '/opt/google/chrome/chrome', headless: true, args: ['--no-sandbox','--disable-dev-shm-usage','--disable-gpu','--force-color-profile=srgb','--font-render-hinting=none'] });
  const page = await browser.newPage();
  const answer = Object.create(null);
  for (const pair of input.pairs) {
    const output = await page.evaluate(async pair => {
      const decode = async data => { const image = new Image(); image.src = 'data:image/png;base64,' + data; await image.decode(); return image; };
      const a = await decode(pair.a), b = await decode(pair.b);
      if (a.width !== b.width || a.height !== b.height) return { width: a.width, height: a.height, different: 0, total: 0, mismatch: true, mask: null };
      const canvas = document.createElement('canvas'); canvas.width = a.width; canvas.height = a.height;
      const ctx = canvas.getContext('2d', { willReadFrequently: true });
      ctx.drawImage(a, 0, 0); const left = ctx.getImageData(0, 0, a.width, a.height).data;
      ctx.clearRect(0, 0, a.width, a.height); ctx.drawImage(b, 0, 0); const right = ctx.getImageData(0, 0, b.width, b.height).data;
      const mask = ctx.createImageData(a.width, a.height); let different = 0;
      for (let i = 0; i < left.length; i += 4) { if (left[i] !== right[i] || left[i+1] !== right[i+1] || left[i+2] !== right[i+2] || left[i+3] !== right[i+3]) { different++; mask.data[i] = 255; mask.data[i+3] = 255; } }
      ctx.putImageData(mask, 0, 0); return { width: a.width, height: a.height, different, total: a.width * a.height, mismatch: false, mask: canvas.toDataURL('image/png').slice(22) };
    }, pair);
    answer[pair.key] = output;
  }
  process.stdout.write(JSON.stringify(answer)); await browser.close();
})().catch(() => { process.stdout.write('{}'); process.exitCode = 1; });
