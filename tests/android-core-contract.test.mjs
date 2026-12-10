import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const activity = fs.readFileSync(
  'android/app/src/main/java/cn/zbzs/liveassistant/MainActivity.kt',
  'utf8',
);
const product = fs.readFileSync(
  'android/app/src/main/java/cn/zbzs/liveassistant/ProductPage.kt',
  'utf8',
);

test('Android entry keeps the three user pages and attended live flow', () => {
  assert.match(activity, /api\.login\(/);
  assert.match(activity, /listOf\(PAGE_LIVE to "直播", PAGE_PRODUCT to "商品", PAGE_PROFILE to "我的"\)/);
  assert.match(activity, /app\/sessions/);
  assert.match(activity, /start-readiness\?mode=attended/);
  assert.match(activity, /"mode" to "attended"/);
});

test('Android product page follows the knowledge, narration, audio and publish flow', () => {
  assert.match(product, /products\/\$id\/enrich/);
  assert.match(product, /products\/\$id\/knowledge/);
  assert.match(product, /products\/\$id\/narration\/generate/);
  assert.match(product, /products\/\$id\/narration-lines\/\$lineId\/audio/);
  assert.match(product, /products\/\$id\/publish/);
});
