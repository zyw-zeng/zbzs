import { api, changePassword, login, logout, resume } from './api.js';
import { renderUsers, renderUser } from './admin.js';
import { renderSettings } from './merchant.js';
import { renderReports } from './reports.js';
import { renderOperations } from './operations.js';
import { el, button, field, errorArea, run, closeDialog, empty, message, notice, showDialog } from './ui.js';

const main = document.querySelector('#main');
const navigation = document.querySelector('#navigation');
const account = document.querySelector('#account');
const accountName = document.querySelector('#account-name');
const logoutButton = document.querySelector('#logout');
const passwordButton = button('修改密码', showPasswordChange, 'btn-small');
account.insertBefore(passwordButton, logoutButton);
const pages = {
  platform_admin: [['/admin', '平台总览'], ['/admin/users', '用户管理'], ['/admin/analytics', '数据分析'], ['/admin/operations', '运行诊断']],
  merchant: [['/merchant', '直播配置'], ['/merchant/reports', '数据统计']],
};
let user = null;
let view = null;

function loginPage(feedback, succeeded = false) {
  navigation.hidden = account.hidden = true;
  const username = el('input', { name: 'username', required: true, maxlength: '128', autocomplete: 'username', spellcheck: 'false' });
  const password = el('input', { name: 'password', type: 'password', required: true, autocomplete: 'current-password' });
  const submit = el('button', { class: 'btn btn-primary', type: 'submit' }, '登录');
  const error = errorArea();
  if (feedback && !succeeded) { error.textContent = feedback; error.hidden = false; }
  const form = el('form', { class: 'surface-body form' }, succeeded && notice(feedback), field('登录账号', username), field('密码', password), error, submit);
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    run(submit, error, async () => {
      user = await login(username.value.trim(), password.value);
      password.value = '';
      await render();
    });
  });
  main.replaceChildren(el('div', { class: 'login-screen' }, el('section', { class: 'surface login-card' },
    el('header', { class: 'surface-head' }, el('div', {}, el('h1', {}, '登录数据端'), el('p', {}, '使用平台或商户账号登录。'))), form)));
}

function showSignedOut(feedback, succeeded = false) {
  user = null;
  view?.abort();
  closeDialog();
  history.replaceState(null, '', '#/login');
  loginPage(feedback, succeeded);
}

function showPasswordChange() {
  if (user?.role !== 'merchant' || passwordButton.disabled || logoutButton.disabled) return;
  const accountAtOpen = user;
  const current = el('input', { name: 'current_password', type: 'password', required: true, autocomplete: 'current-password' });
  const next = el('input', { name: 'new_password', type: 'password', required: true, autocomplete: 'new-password' });
  const confirmation = el('input', { name: 'confirm_password', type: 'password', required: true, autocomplete: 'new-password' });
  const submit = el('button', { type: 'submit', class: 'btn btn-primary' }, '确认修改');
  const feedback = errorArea();
  const form = el('form', { class: 'form' }, notice('修改后，Web 和 Android 会话都会退出，正在运行的助播将停声。请使用新密码重新登录。'),
    field('当前密码', current), field('新密码', next, '输入 12 至 300 个字符。'), field('确认新密码', confirmation), feedback, submit);
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    if (passwordButton.disabled || user !== accountAtOpen || !form.closest('dialog')?.open) return;
    run(submit, feedback, async () => {
      if (!current.value || Array.from(current.value).length > 300) throw new Error('当前密码须为 1 至 300 个字符。');
      const length = Array.from(next.value).length;
      if (!next.value.trim() || length < 12 || length > 300) throw new Error('新密码须为 12 至 300 个字符，并至少包含一个非空白字符。');
      if (next.value !== confirmation.value) throw new Error('两次输入的新密码不一致。');
      if (current.value === next.value) throw new Error('新密码须与当前密码不同。');
      passwordButton.disabled = true;
      current.readOnly = next.readOnly = confirmation.readOnly = true;
      try {
        const changed = await changePassword(current.value, next.value);
        form.reset();
        if (changed && user === accountAtOpen && !logoutButton.disabled) showSignedOut('密码已修改。请使用新密码重新登录。', true);
      } catch (error) {
        if (user !== accountAtOpen || !form.closest('dialog')?.open || error.name === 'AbortError') return;
        if (error.code === 'current_password_incorrect') {
          current.value = '';
          throw new Error('当前密码不正确，请核对后重试。');
        }
        if (error.code === 'password_unchanged') throw new Error('新密码须与当前密码不同。');
        if (error.status === 422) throw new Error('请核对当前密码和新密码的格式。');
        if (error.status === 401 || error.status === 403) throw new Error('登录状态已变化，请重新登录后再试。');
        if (!error.status || error.status === 408 || error.status >= 500) {
          form.reset();
          throw new Error('暂时无法确认修改结果。可尝试用新密码重新登录。');
        }
        throw new Error('暂时无法修改密码，请稍后重试。');
      } finally {
        current.readOnly = next.readOnly = confirmation.readOnly = false;
        passwordButton.disabled = false;
      }
    });
  });
  showDialog('修改密码', form);
  form.closest('dialog').addEventListener('close', () => form.reset(), { once: true });
  current.focus();
}

function currentRoute() {
  const value = location.hash.slice(1);
  const [path, query] = value.split('?', 2);
  return { path, search: new URLSearchParams(query) };
}

const uuidPattern = /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i;

async function render() {
  view?.abort();
  closeDialog();
  const controller = new AbortController();
  view = controller;
  if (!user || !pages[user.role]) { loginPage(user ? '当前账号没有数据端权限。' : undefined); return; }

  let { path, search } = currentRoute();
  const routes = pages[user.role];
  const detail = user.role === 'platform_admin' && /^\/admin\/users\/([\w-]+)$/.exec(path);
  if (!detail && !routes.some(([route]) => route === path)) {
    path = routes[0][0];
    search = new URLSearchParams();
    history.replaceState(null, '', `#${path}`);
  }
  const sessionId = search.get('session_id') || '';
  const taskId = search.get('task_id') || '';
  const faqId = search.get('faq_id') || '';
  const audioRoomId = search.get('section') === 'audio-readiness' ? search.get('room_id') || '' : '';
  navigation.hidden = account.hidden = false;
  passwordButton.hidden = user.role !== 'merchant';
  accountName.textContent = user.role === 'platform_admin' ? `${user.username} · 平台管理员` : `${user.username} · ${user.workspace_name || '商户'}`;
  navigation.replaceChildren(...routes.map(([route, name]) => el('a', {
    href: `#${route}`, 'aria-current': (detail ? '/admin/users' : path) === route ? 'page' : null,
  }, name)));
  const content = el('div', { class: 'stack' }, empty('正在加载…'));
  main.replaceChildren(content);
  const scoped = (endpoint, options = {}) => api(endpoint, { ...options, signal: options.signal || controller.signal });
  try {
    if (detail) await renderUser(content, scoped, detail[1], search, user, controller.signal);
    else if (path === '/admin/users') await renderUsers(content, scoped, search, controller.signal);
    else if (path === '/admin/operations' && user.role === 'platform_admin') await renderOperations(content, scoped, controller.signal);
    else if (path === '/merchant') await renderSettings(content, scoped, user, controller.signal,
      { faqId: uuidPattern.test(faqId) ? faqId.toLowerCase() : '',
        audioRoomId: uuidPattern.test(audioRoomId) ? audioRoomId.toLowerCase() : '' });
    else await renderReports(content, scoped, user.role === 'platform_admin' ? 'admin' : 'merchant', {
      overview: path === '/admin', userId: search.get('user_id') || '',
      account: user,
      sessionId: path === '/merchant/reports' && uuidPattern.test(sessionId) ? sessionId.toLowerCase() : '',
      taskId: uuidPattern.test(taskId) ? taskId.toLowerCase() : '',
      signal: controller.signal,
    });
  } catch (error) {
    if (!controller.signal.aborted) {
      content.replaceChildren(el('p', { class: 'inline-error', role: 'alert' }, message(error)), button('重新加载', render));
    }
  }
}

async function start() {
  try { user = await resume(); await render(); }
  catch (error) {
    main.replaceChildren(el('div', { class: 'stack' }, el('p', { class: 'inline-error', role: 'alert' }, message(error)), button('重试连接', start)));
  }
}

logoutButton.addEventListener('click', async () => {
  logoutButton.disabled = true;
  view?.abort();
  closeDialog();
  let feedback;
  try { await logout(); }
  catch (error) { if (error.status !== 401) feedback = '当前浏览器已退出，服务端退出请求未能确认。'; }
  finally {
    showSignedOut(feedback);
    logoutButton.disabled = false;
  }
});

document.querySelector('.skip-link').addEventListener('click', (event) => { event.preventDefault(); main.focus(); });
window.addEventListener('hashchange', render);
window.addEventListener('live:session-ended', () => {
  showSignedOut('会话已结束，请重新登录。');
});
start();
