import { el, button, panel, facts, empty, errorArea, run, datetime } from './ui.js';

const counts = new Intl.NumberFormat('zh-CN');
const refreshInterval = 60_000;

export function deviceStatusPanel(api) {
  const snapshot = el('div', { class: 'stack' }, empty('正在读取设备状态…'));
  const error = errorArea();
  const refresh = button('刷新设备', load, 'btn-small');
  let hasSnapshot = false;
  let refreshTimer;

  async function load() {
    if (!snapshot.isConnected || refresh.disabled) return;
    window.clearTimeout(refreshTimer);
    refresh.textContent = '读取设备中…';
    snapshot.setAttribute('aria-busy', 'true');
    await run(refresh, error, async () => {
      const { data } = await api('/reports/device-status');
      if (!snapshot.isConnected) return;
      snapshot.replaceChildren(facts([
        ['工作区在线设备', counts.format(data.online_devices)],
        ['USB 路由就绪', counts.format(data.usb_ready_devices)],
        ['最近在线上报', datetime(data.latest_online_at)],
        ['快照时间', datetime(data.as_of)],
      ]));
      if (!data.online_devices) snapshot.append(empty('当前没有在线 Android 设备。'));
      snapshot.append(el('p', { class: 'muted small' }, 'USB 路由状态来自 Android 上报。观众侧听音需要独立核对。'));
      hasSnapshot = true;
    });
    if (!snapshot.isConnected) return;
    if (!error.hidden) {
      if (hasSnapshot) error.append(' 下方显示上次成功的快照。');
      else snapshot.replaceChildren(empty('暂时无法读取当前设备状态。'));
    }
    refresh.textContent = error.hidden ? '刷新设备' : '重试读取设备';
    snapshot.removeAttribute('aria-busy');
    refreshTimer = window.setTimeout(load, refreshInterval);
  }

  return {
    load,
    element: panel('Android 设备状态', '显示当前工作区的快照，不随报表时间或直播间筛选变化。',
      el('div', { class: 'surface-body stack' }, error, snapshot), refresh),
  };
}
