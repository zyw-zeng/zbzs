import { api, login, logout, resume } from './api.js';
import { renderUsers, renderUser } from './admin.js';
import { renderSettings } from './merchant.js';
import { renderReports } from './reports.js';
import { renderOperations } from './operations.js';
import { el, button, field, errorArea, run, closeDialog, empty, message } from './ui.js';

const main = document.querySelector('#main');
const navigation = document.querySelector('#navigation');
const account = document.querySelector('#account');
const accountName = document.querySelector('#account-name');
const logoutButton = document.querySelector('#logout');
const pages = {
  platform_admin: [['/admin', '平台总览'], ['/admin/users', '用户管理'], ['/admin/analytics', '数据分析'], ['/admin/operations', '运行诊断']],
  merchant: [['/merchant', '直播配置'], ['/merchant/reports', '数据统计']],
};
let user = null;
let view = null;

function loginPage(feedback) {
  navigation.hidden = account.hidden = true;
  const username = el('input', { name: 'username', required: true, maxlength: '128', autocomplete: 'username', spellcheck: 'false' });
  const password = el('input', { name: 'password', type: 'password', required: true, autocomplete: 'current-password' });
  const submit = el('button', { class: 'btn btn-primary', type: 'submit' }, '登录');
  const error = errorArea();
  if (feedback) { error.textContent = feedback; error.hidden = false; }
  const form = el('form', { class: 'surface-body form' }, field('登录账号', username), field('密码', password), error, submit);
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

function currentRoute() {
  const value = location.hash.slice(1);
  const [path, query] = value.split('?', 2);
  return { path, search: new URLSearchParams(query) };
}

const sceneIdPattern = /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i;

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
  navigation.hidden = account.hidden = false;
  accountName.textContent = user.role === 'platform_admin' ? `${user.username} · 平台管理员` : `${user.username} · ${user.workspace_name || '商户'}`;
  navigation.replaceChildren(...routes.map(([route, name]) => el('a', {
    href: `#${route}`, 'aria-current': (detail ? '/admin/users' : path) === route ? 'page' : null,
  }, name)));
  const content = el('div', { class: 'stack' }, empty('正在加载…'));
  main.replaceChildren(content);
  const scoped = (endpoint, options = {}) => api(endpoint, { ...options, signal: options.signal || controller.signal });
  try {
    if (detail) await renderUser(content, scoped, detail[1], search);
    else if (path === '/admin/users') await renderUsers(content, scoped, search, controller.signal);
    else if (path === '/admin/operations' && user.role === 'platform_admin') await renderOperations(content, scoped, controller.signal);
    else if (path === '/merchant') await renderSettings(content, scoped, user, controller.signal);
    else await renderReports(content, scoped, user.role === 'platform_admin' ? 'admin' : 'merchant', {
      overview: path === '/admin', userId: search.get('user_id') || '',
      sessionId: path === '/merchant/reports' && sceneIdPattern.test(sessionId) ? sessionId.toLowerCase() : '',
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
    user = null;
    history.replaceState(null, '', '#/login');
    loginPage(feedback);
    logoutButton.disabled = false;
  }
});

document.querySelector('.skip-link').addEventListener('click', (event) => { event.preventDefault(); main.focus(); });
window.addEventListener('hashchange', render);
window.addEventListener('live:session-ended', () => {
  user = null;
  view?.abort();
  closeDialog();
  history.replaceState(null, '', '#/login');
  loginPage('会话已结束，请重新登录。');
});
start();
