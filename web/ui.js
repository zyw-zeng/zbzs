export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (name.startsWith('on')) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? '' : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child != null && child !== false) node.append(child instanceof Node ? child : String(child));
  }
  return node;
}

export function button(label, action, variant = '') {
  return el('button', { type: 'button', class: `btn ${variant}`.trim(), onclick: action }, label);
}

export function field(label, input, hint) {
  return el('label', { class: 'field' }, el('span', {}, label), input, hint && el('small', {}, hint));
}

export function options(values, selected) {
  return values.map(([value, text, disabled]) => el('option', {
    value, selected: String(value) === String(selected), disabled,
  }, text));
}

export function heading(title, description, action) {
  return el('header', { class: 'view-heading' }, el('div', {}, el('h1', {}, title), description && el('p', {}, description)), action);
}

export function panel(title, description, content, action) {
  return el('section', { class: 'surface' }, el('header', { class: 'surface-head' },
    el('div', {}, el('h2', {}, title), description && el('p', {}, description)), action), content);
}

export function table(labels, rows) {
  return el('div', { class: 'table-scroll' }, el('table', { class: 'data-table' },
    el('thead', {}, el('tr', {}, labels.map((label) => el('th', { scope: 'col' }, label)))),
    el('tbody', {}, rows.map((row) => el('tr', {}, row.map((cell) => el('td', {}, cell ?? '—')))))));
}

export function facts(entries) {
  return el('dl', { class: 'facts' }, entries.map(([label, value]) => el('div', {}, el('dt', {}, label), el('dd', {}, value ?? '—'))));
}

export function empty(text) { return el('p', { class: 'empty', role: 'status' }, text); }

export function notice(text, className = 'notice') { return el('p', { class: className, role: 'status' }, text); }

export function message(error) {
  if (error?.status === 422) {
    const issue = error.details?.fields?.[0] || (Array.isArray(error.details) ? error.details[0] : error.details);
    const fieldName = Array.isArray(issue?.loc) ? issue.loc.at(-1) : issue?.field?.split('.').at(-1);
    const fields = { username: '登录账号', workspace_name: '商户名称', valid_until: '服务有效期', reason: '操作原因', room_key: '直播间标识', authorization_ref: '授权引用', question: '问题', answer: '答复' };
    if (fields[fieldName]) return `请核对${fields[fieldName]}。${issue.message || issue.msg || ''}`;
  }
  return error?.name === 'TypeError' ? '无法连接服务，请检查网络后重试。' : (error?.message || '请求未完成，请稍后重试。');
}

export function errorArea() { return el('p', { class: 'inline-error', role: 'alert', hidden: true }); }

export async function run(control, feedback, execute) {
  if (control.disabled) return;
  control.disabled = true;
  feedback.hidden = true;
  try { await execute(); }
  catch (error) {
    if (error.name !== 'AbortError') {
      feedback.textContent = message(error);
      feedback.hidden = false;
    }
  } finally { control.disabled = false; }
}

const dateTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
const dateOnly = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' });

export function datetime(value) {
  const date = new Date(value);
  return value && Number.isFinite(date.valueOf()) ? dateTime.format(date) : '—';
}

export function businessDay(value = Date.now()) {
  return dateOnly.format(new Date(value));
}

export function validityDay(value) {
  if (!value) return '';
  return /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : businessDay(Date.parse(value) - 1);
}

const states = {
  active: ['有效', 'success'], enabled: ['有效', 'success'], expired: ['已到期', 'warning'], disabled: ['已停用', 'danger'],
  ready: ['待开场', ''], starting: ['准备中', 'warning'], stopping: ['结束中', 'warning'],
  ended: ['已结束', 'success'], stopped: ['已结束', 'success'], completed: ['已结束', 'success'],
  failed: ['失败', 'danger'], interrupted: ['已中断', 'warning'], paused: ['已暂停', 'warning'],
};

export function pill(value, label) {
  const [text, variant] = states[value] || [value || '未知', ''];
  return el('span', { class: `pill ${variant}`.trim() }, label || text);
}

export function query(values) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value != null && value !== '') params.set(key, value);
  }
  const text = params.toString();
  return text ? `?${text}` : '';
}

const dialog = document.querySelector('#dialog');
const dialogBody = document.querySelector('#dialog-content');
document.querySelector('#dialog-close').onclick = () => dialog.close();
dialog.addEventListener('close', () => {
  if (!dialog.open) dialogBody.replaceChildren();
});

export function showDialog(title, content) {
  document.querySelector('#dialog-title').textContent = title;
  dialogBody.replaceChildren(content);
  if (!dialog.open) dialog.showModal();
}

export function closeDialog() { if (dialog.open) dialog.close(); }
