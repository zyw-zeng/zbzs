import { el } from './ui.js';

const uuid = /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i;

export function merchantDisplayName(workspace, username) {
  return workspace && username && workspace !== username ? `${workspace} · ${username}` : workspace || username || '商户';
}

export function reportMerchant(scene) {
  const { merchant_user_id: id, merchant_username: username, workspace_name: workspace } = scene;
  const label = merchantDisplayName(workspace, username);
  if (!username || typeof id !== 'string' || !uuid.test(id)) return label;
  return el('a', { class: 'button-link', href: `#/admin/users/${encodeURIComponent(id)}`,
    'aria-label': `查看商户账号 ${label}`, 'data-merchant-scene': scene.id }, label);
}
