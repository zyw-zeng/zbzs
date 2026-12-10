import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const service = fs.readFileSync(
  'android/app/src/main/java/cn/zbzs/liveassistant/PlaybackService.kt',
  'utf8',
);
const usb = fs.readFileSync(
  'android/app/src/main/java/cn/zbzs/liveassistant/UsbAudio.kt',
  'utf8',
);
const activity = fs.readFileSync(
  'android/app/src/main/java/cn/zbzs/liveassistant/MainActivity.kt',
  'utf8',
);

test('device route status includes the diagnostic fields required by the device protocol', () => {
  assert.match(service, /device_version/);
  assert.match(service, /last_seq/);
  assert.match(service, /last_receipt_status/);
  assert.match(service, /last_receipt_at/);
  assert.match(service, /take\(100\)/);
});

test('notification permission is requested before starting the device channel', () => {
  assert.match(activity, /POST_NOTIFICATIONS/);
  assert.match(activity, /ensurePermissions\(notificationPermissions\(\), proceedOnDenied = true\)/);
  assert.match(activity, /openDeviceChannel\(\)/);
  assert.match(activity, /通知栏权限：/);
});

test('USB playback and loopback keep the selected physical routes', () => {
  assert.match(usb, /setPreferredDevice\(output\)/);
  assert.match(usb, /track\.routedDevice\?\.id != output\.id/);
  assert.match(usb, /AudioRecord\.Builder/);
  assert.match(usb, /record\.setPreferredDevice\(input\)/);
  assert.match(usb, /record\.routedDevice\?\.id != input\.id/);
});
