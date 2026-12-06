import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const source = fs.readFileSync(
  'android/app/src/main/java/cn/zbzs/liveassistant/ComposePrototypeActivity.kt',
  'utf8',
);

test('Compose Android core page uses the real LiveApi session and content endpoints', () => {
  assert.match(source, /api\.login\(/);
  assert.match(source, /app\/sessions/);
  assert.match(source, /start-readiness/);
  assert.match(source, /products\/\$\{encode\(id\)\}\/publish/);
  assert.match(source, /narration\/generate/);
  assert.match(source, /listOf\("直播", "内容", "我的"\)/);
});
