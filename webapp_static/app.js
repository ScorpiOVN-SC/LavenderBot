'use strict';
/* Lavender Park — Telegram Mini App. No innerHTML anywhere: all text goes through textContent. */
const tg = window.Telegram && window.Telegram.WebApp;

/* Telegram theme parameters drive the surface/text roles; Lavender remains the brand accent. */
function applyTelegramTheme() {
  const root = document.documentElement;
  const dark = !tg || tg.colorScheme !== 'light';
  root.dataset.theme = dark ? 'dark' : 'light';
  const p = (tg && tg.themeParams) || {};
  const set = (name, value) => { if (typeof value === 'string' && /^#[0-9a-f]{6}$/i.test(value)) root.style.setProperty(name, value); };
  if (p.bg_color) set('--md-background', p.bg_color);
  if (p.secondary_bg_color) set('--md-surface-container', p.secondary_bg_color);
  if (p.text_color) set('--md-on-surface', p.text_color);
  if (p.hint_color) set('--md-on-surface-variant', p.hint_color);
  if (p.section_separator_color) set('--md-outline-variant', p.section_separator_color);
  const pageColor = p.bg_color || (dark ? '#100d18' : '#f6f1fa');
  const themeMeta = document.querySelector('meta[name="theme-color"]');
  if (themeMeta) themeMeta.setAttribute('content', p.header_bg_color || pageColor);
  if (tg) {
    try {
      tg.setHeaderColor(p.header_bg_color || pageColor);
      tg.setBackgroundColor(pageColor);
    } catch (e) {}
  }
}
function impact(style) {
  try { if (tg && tg.HapticFeedback) tg.HapticFeedback.impactOccurred(style || 'light'); } catch (e) {}
}
applyTelegramTheme();
if (tg) {
  try { tg.ready(); tg.expand(); tg.onEvent('themeChanged', applyTelegramTheme); } catch (e) {}
}

const $app = document.getElementById('app'), $tabs = document.getElementById('tabs'),
      $overlay = document.getElementById('overlay'), $toast = document.getElementById('toast');
const NS = 'http://www.w3.org/2000/svg';

/* One delegated listener keeps haptics consistent without touching screen handlers. */
document.addEventListener('pointerdown', e => {
  const control = e.target && e.target.closest && e.target.closest('button:not([disabled]), .choice, .card.click');
  if (control) impact('light');
}, { passive: true });

/* ---------- tiny DOM helpers ---------- */
function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'value') e.value = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat(Infinity)) { if (c == null || c === false) continue; e.append(c.nodeType ? c : document.createTextNode(String(c))); }
  return e;
}
function richText(source, className) {
  const root = h('span', className ? { class: className } : {});
  const parser = new DOMParser();
  const doc = parser.parseFromString('<body>' + String(source || '') + '</body>', 'text/html');
  const allowed = new Set(['B','STRONG','I','EM','U','S','DEL','CODE','PRE','BR','A']);
  const copy = (node, parent) => {
    if (node.nodeType === Node.TEXT_NODE) { parent.append(document.createTextNode(node.nodeValue || '')); return; }
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    if (!allowed.has(node.tagName)) { [...node.childNodes].forEach(n => copy(n, parent)); return; }
    const el = document.createElement(node.tagName.toLowerCase());
    if (node.tagName === 'A') { const href = node.getAttribute('href') || ''; if (/^(https:\/\/|tg:\/\/)/i.test(href)) { el.href = href; el.rel = 'noopener noreferrer'; } else { [...node.childNodes].forEach(n => copy(n, parent)); return; } }
    [...node.childNodes].forEach(n => copy(n, el)); parent.append(el);
  };
  [...doc.body.childNodes].forEach(n => copy(n, root)); return root;
}
function editorToolbar(area) {
  const tools = [['B','<b>','</b>'],['I','<i>','</i>'],['U','<u>','</u>'],['Код','<code>','</code>']];
  return h('div', { class: 'format-tools' }, tools.map(([label, open, close]) => h('button', { type:'button', class:'btn sm soft', onclick:() => { const a=area.selectionStart,b=area.selectionEnd,v=area.value; area.setRangeText(open+v.slice(a,b)+close,a,b,'select'); area.focus(); } }, label)));
}
function svg(paths, extra) {
  const s = document.createElementNS(NS, 'svg'); s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('fill', 'none');
  s.setAttribute('stroke', 'currentColor'); s.setAttribute('stroke-width', '1.8'); s.setAttribute('stroke-linecap', 'round'); s.setAttribute('stroke-linejoin', 'round');
  for (const d of paths) { const p = document.createElementNS(NS, 'path'); p.setAttribute('d', d); s.append(p); }
  if (extra) for (const [k, v] of Object.entries(extra)) s.setAttribute(k, v);
  return s;
}
function sprig(cls) {
  const s = document.createElementNS(NS, 'svg'); s.setAttribute('viewBox', '0 0 120 160'); if (cls) s.setAttribute('class', cls);
  const g = (d, c, w) => { const p = document.createElementNS(NS, 'path'); p.setAttribute('d', d); p.setAttribute('fill', 'none'); p.setAttribute('stroke', c); p.setAttribute('stroke-width', w); p.setAttribute('stroke-linecap', 'round'); s.append(p); };
  g('M60 158 C60 110 58 70 60 20', '#8b6bff', 3);
  for (let i = 0; i < 9; i++) { const y = 24 + i * 11, w = 11 - i * 0.6;
    for (const sx of [-1, 1]) { const e = document.createElementNS(NS, 'ellipse'); e.setAttribute('cx', 60 + sx * (w * 0.8)); e.setAttribute('cy', y + (sx > 0 ? 4 : 0));
      e.setAttribute('rx', w * 0.75); e.setAttribute('ry', 5.2); e.setAttribute('fill', i % 2 ? '#b79cff' : '#8b6bff'); e.setAttribute('transform', `rotate(${sx * 28} ${60 + sx * (w * 0.8)} ${y})`); s.append(e); } }
  return s;
}
const ICONS = {
  home: ['M3 11l9-8 9 8', 'M5 10v10h14V10'], info: ['M12 22a10 10 0 100-20 10 10 0 000 20z', 'M12 16v-5', 'M12 8h.01'],
  build: ['M21 8l-9-5-9 5 9 5 9-5z', 'M3 8v8l9 5 9-5V8', 'M12 13v8'], form: ['M6 3h9l4 4v14H6z', 'M14 3v5h5', 'M9 13h7M9 17h7'],
  list: ['M8 6h13M8 12h13M8 18h13', 'M3 6h.01M3 12h.01M3 18h.01'], search: ['M11 19a8 8 0 100-16 8 8 0 000 16z', 'M21 21l-4.3-4.3'],
  gear: ['M12 15a3 3 0 100-6 3 3 0 000 6z', 'M19.4 15a1.7 1.7 0 00.3 1.8l.1.1a2 2 0 11-2.8 2.8l-.1-.1a1.7 1.7 0 00-1.8-.3 1.7 1.7 0 00-1 1.5V21a2 2 0 11-4 0v-.1a1.7 1.7 0 00-1.1-1.5 1.7 1.7 0 00-1.8.3l-.1.1a2 2 0 11-2.8-2.8l.1-.1a1.7 1.7 0 00.3-1.8 1.7 1.7 0 00-1.5-1H3a2 2 0 110-4h.1a1.7 1.7 0 001.5-1.1 1.7 1.7 0 00-.3-1.8l-.1-.1a2 2 0 112.8-2.8l.1.1a1.7 1.7 0 001.8.3H9a1.7 1.7 0 001-1.5V3a2 2 0 114 0v.1a1.7 1.7 0 001 1.5 1.7 1.7 0 001.8-.3l.1-.1a2 2 0 112.8 2.8l-.1.1a1.7 1.7 0 00-.3 1.8V9a1.7 1.7 0 001.5 1H21a2 2 0 110 4h-.1a1.7 1.7 0 00-1.5 1z']
};
const tab = (id, label, icon, badge) => ({ id, label, icon, badge });

/* ---------- api ---------- */
async function api(action, data) {
  let res;
  try {
    res = await fetch('/api/' + action, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Init-Data': (tg && tg.initData) || '' }, body: JSON.stringify(data || {}) });
  } catch (e) { throw Object.assign(new Error('Нет соединения с сервером.'), { code: 'network' }); }
  let j = {}; try { j = await res.json(); } catch (e) {}
  if (!res.ok) throw Object.assign(new Error(j.error || 'Ошибка запроса'), { code: j.code || 'error', status: res.status });
  return j;
}

/* ---------- ui helpers ---------- */
let toastTimer;
function toast(msg, bad) { $toast.textContent = msg; $toast.className = 'toast' + (bad ? ' err' : ''); $toast.hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => { $toast.hidden = true; }, 2800);
  try { tg && tg.HapticFeedback && tg.HapticFeedback.notificationOccurred(bad ? 'error' : 'success'); } catch (e) {} }
function sheet(content) {
  return new Promise(resolve => {
    const close = v => { $overlay.hidden = true; $overlay.replaceChildren(); resolve(v); };
    const box = h('div', { class: 'sheet' }, typeof content === 'function' ? content(close) : content);
    $overlay.replaceChildren(box); $overlay.hidden = false;
    $overlay.onclick = e => { if (e.target === $overlay) close(null); };
  });
}
function confirmSheet(title, text, okLabel, kind) {
  return sheet(close => [h('h3', {}, title), text ? h('p', { class: 'muted pre', style: 'margin-bottom:16px' }, text) : null,
    h('div', { class: 'row' }, h('button', { class: 'btn ' + (kind || ''), onclick: () => close(true) }, okLabel || 'Подтвердить'), h('button', { class: 'btn soft', onclick: () => close(false) }, 'Отмена'))]).then(v => !!v);
}
async function busy(btn, fn) {
  if (btn.disabled) return; btn.disabled = true;
  try { return await fn(); } catch (e) { toast(e.message, true); } finally { btn.disabled = false; }
}
const loading = () => h('div', { class: 'spin', role: 'status', 'aria-label': 'Загрузка' });
function openUrl(u) { try { if (tg && /^https:\/\/t\.me\//.test(u)) tg.openTelegramLink(u); else if (tg) tg.openLink(u); else window.open(u, '_blank', 'noopener'); } catch (e) { window.open(u, '_blank', 'noopener'); } }
const fmtDate = s => { if (!s) return ''; const d = new Date(String(s).replace(' ', 'T') + (/[zZ+]/.test(String(s)) ? '' : 'Z')); return isNaN(d) ? String(s) : d.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' }); };
const STATE = { created: ['Заявка не отправлена', ''], sended: ['На рассмотрении', 'warn'], applied: ['Одобрена', 'ok'], blocked: ['Подача ограничена', 'bad'], canceled: ['Отклонена', 'bad'], canceled_final: ['Окончательный отказ', 'bad'] };
const pill = st => h('span', { class: 'pill ' + (STATE[st] ? STATE[st][1] : '') }, STATE[st] ? STATE[st][0] : st);
function serverMark(cls) {
  const logoUrl = new URL('/static/lavender-mark.png?v=2', window.location.origin).toString();
  const img = h('img', { class: cls, src: logoUrl, alt: 'Логотип Lavender Park' });
  img.loading = 'eager'; img.decoding = 'async';
  img.addEventListener('error', () => {
    const fallback = h('span', { class: cls + ' logo-fallback', role: 'img', 'aria-label': 'Lavender Park' }, 'L');
    img.replaceWith(fallback);
  }, { once: true });
  return img;
}
function choiceLabel(value) {
  let label = '';
  if (typeof value === 'string' || typeof value === 'number') label = String(value).trim();
  else if (value && typeof value === 'object') {
    if (typeof Element !== 'undefined' && value instanceof Element) label = (value.textContent || '').trim();
    else for (const key of ['text', 'label', 'title', 'value', 'name', 'caption', 'button_text']) {
      const candidate = value[key];
      if (typeof candidate === 'string' || typeof candidate === 'number') {
        label = String(candidate).trim(); if (label) break;
      }
    }
  }
  if (/^(?:\[object\s+[^]]+\]|object\s+(?:html\s*)?button|htmlbuttonelement)$/i.test(label)) return '';
  return label;
}
function choiceOptions(question) {
  return Array.isArray(question.choices) ? [...new Set(question.choices.map(choiceLabel).filter(Boolean))] : [];
}
const topbar = (right) => h('div', { class: 'topbar' },
  h('div', { class: 'brand' }, serverMark('brand-mark'), h('span', {}, 'Lavender Park')),
  right || null);
const title = (t, sub) => h('div', { style: 'margin:0 2px 3px' }, h('h1', { style: 'font-size:24px' }, t), sub ? h('p', { class: 'muted', style: 'margin-top:6px' }, sub) : null);
const notice = (t, text, actions) => h('div', { class: 'card center' }, h('h3', { style: 'margin-bottom:8px' }, t), text ? h('p', { class: 'muted pre' }, text) : null, actions ? h('div', { class: 'row', style: 'justify-content:center;margin-top:16px' }, actions) : null);

/* ---------- router ---------- */
const ME = { v: null };
const nav = { stack: [] };
const SCREENS = {};
function go(name, params) { nav.stack.push({ name, params: params || {} }); show(); }
function root(name, params) { nav.stack = [{ name, params: params || {} }]; show(); }
function back() { if (nav.stack.length > 1) { nav.stack.pop(); show(); } }
function appScreen(node) { if (node && node.classList) node.classList.add('app-screen'); return node; }
function swap(name, params) { nav.stack[nav.stack.length - 1] = { name, params: params || {} }; show(); }
if (tg && tg.BackButton) tg.BackButton.onClick(back);

async function show() {
  const cur = nav.stack[nav.stack.length - 1];
  if (tg && tg.BackButton) { nav.stack.length > 1 ? tg.BackButton.show() : tg.BackButton.hide(); }
  $app.replaceChildren(loading());
  try {
    const node = await SCREENS[cur.name](cur.params);
    if (cur !== nav.stack[nav.stack.length - 1]) return;
    $app.replaceChildren(appScreen(node)); window.scrollTo(0, 0);
  } catch (e) { if (cur === nav.stack[nav.stack.length - 1]) $app.replaceChildren(appScreen(errorScreen(e))); }
  renderTabs();
}
function errorScreen(e) {
  if (e.code === 'disabled') return h('div', {}, topbar(), notice('Мини-приложение отключено', 'Администрация временно отключила мини-приложение. Пользуйтесь ботом — загляните позже.'));
  if (e.code === 'unauthorized') return h('div', {}, topbar(), notice('Откройте из Telegram', 'Это приложение работает только внутри Telegram: нажмите кнопку «Открыть» в боте.'));
  return h('div', {}, topbar(), notice('Не удалось загрузить', e.message, [h('button', { class: 'btn', onclick: show }, 'Повторить')]));
}

/* ---------- tabs ---------- */
const TAB_OF = { home: 'home', about: 'about', build: 'build', branch: 'build', apply: 'apply', status: 'apply', queue: 'queue', card: 'queue', search: 'search', manage: 'manage' };
function tabsFor() {
  const m = ME.v; if (!m) return [];
  if (m.user.is_admin) return [tab('queue', 'Заявки', 'list', m.pending), tab('search', 'Поиск', 'search'), tab('manage', 'Управление', 'gear'), tab('about', 'Сервер', 'info')];
  const t = [tab('home', 'Главная', 'home'), tab('about', 'Сервер', 'info')];
  if (m.build_available) t.push(tab('build', 'Сборка', 'build'));
  t.push(tab('apply', 'Заявка', 'form')); return t;
}
const TAB_ROOT = { home: 'home', about: 'about', build: 'build', apply: 'status', queue: 'queue', search: 'search', manage: 'manage' };
function renderTabs() {
  const list = tabsFor(), cur = TAB_OF[nav.stack[nav.stack.length - 1].name] || (nav.stack[0] && TAB_OF[nav.stack[0].name]);
  $tabs.hidden = !list.length; if (!list.length) return;
  $tabs.replaceChildren(...list.map(t => h('button', { class: t.id === cur ? 'on' : '', onclick: () => root(TAB_ROOT[t.id]) }, svg(ICONS[t.icon]), t.badge ? h('span', { class: 'badge' }, t.badge) : null, t.label)));
}
async function loadMe() { ME.v = await api('me'); return ME.v; }

/* ---------- user screens ---------- */
SCREENS.home = async () => {
  const m = await loadMe(), st = m.state, wrap = h('div', { class: 'screen screen-home' });
  const cta = [];
  if (st === 'created') cta.push(m.applications_open ? h('button', { class: 'btn', onclick: () => root('apply') }, m.retry_available ? 'Подать заново' : 'Подать заявку') : h('button', { class: 'btn', disabled: true }, 'Приём заявок закрыт'));
  if (st === 'applied') { cta.push(h('button', { class: 'btn', onclick: e => busy(e.target, getInvite) }, 'Получить ссылку')); cta.push(h('button', { class: 'btn ghost', onclick: () => root('build') }, 'Сборка')); }
  if (st === 'sended' || st === 'blocked' || st === 'canceled' || st === 'canceled_final') cta.push(h('button', { class: 'btn', onclick: () => root('status') }, 'Статус заявки'));
  cta.push(h('button', { class: 'btn ghost', onclick: () => root('about') }, 'Узнать больше'));
  wrap.append(topbar(pill(st)),
    h('section', { class: 'hero' }, h('h1', {}, 'Открой Minecraft по-новому!'), h('p', { class: 'pre' }, m.welcome), h('div', { class: 'row' }, cta)));
  wrap.append(h('h2', {}, 'Стань частью Lavender'));
  const stepIcons = [['M3 12l18-9-7 18-3-7-8-2z','M11 14l4-4'],['M12 3v3m0 12v3M5.6 5.6l2.1 2.1m8.6 8.6 2.1 2.1M3 12h3m12 0h3'],['M5 12l4 4L19 6']];
  [['01', 'Подай заявку', 'Ответь на несколько вопросов о себе — это займёт пару минут.'], ['02', 'Дождись решения', 'Администрация рассмотрит заявку, ты получишь уведомление в Telegram.'], ['03', 'Заходи на сервер', 'После одобрения придёт ссылка для вступления и станет доступна сборка.']]
    .forEach(([n, t, d], i) => wrap.append(h('div', { class: 'card step step-card step-card--' + (i + 1) }, h('div', { class: 'step-number' }, n, svg(stepIcons[i])), h('div', { class:'step-copy' }, h('h3', {}, t), h('p', { class: 'muted small' }, d)))));
  return wrap;
};
async function getInvite() { const r = await api('invite'); await sheet(close => [h('h3', {}, 'Ссылка для вступления'), h('p', { class: 'pre', style: 'word-break:break-all;margin-bottom:14px' }, r.link),
  h('div', { class: 'row' }, h('button', { class: 'btn', onclick: () => { openUrl(r.link); close(true); } }, 'Открыть'), h('button', { class: 'btn soft', onclick: async () => { try { await navigator.clipboard.writeText(r.link); toast('Скопировано'); } catch (e) { toast('Не удалось скопировать', true); } } }, 'Копировать'), h('button', { class: 'btn soft', onclick: () => close(false) }, 'Закрыть'))]); }

SCREENS.about = async () => {
  const [m, d] = await Promise.all([ME.v ? ME.v : loadMe(), api('server')]);
  return h('div', { class: 'screen screen-about' }, topbar(),
    title('О сервере'), h('div', { class: 'card about-copy' }, richText(d.text, 'pre')),
    d.video_url ? h('video', { class:'server-video', src:d.video_url, controls:true, autoplay:true, muted:true, playsinline:true, preload:'metadata' }) : null,
    d.rules_url ? h('button', { class:'btn block soft', onclick:() => openUrl(d.rules_url) }, 'Правила сервера') : null,
    d.has_video && !d.video_url ? h('button', { class: 'btn block', onclick: e => busy(e.target, async () => { await api('server_video'); toast('Видео отправлено в чат с ботом'); }) }, 'Открыть видео в Telegram') : null);
};

SCREENS.status = async () => {
  const m = await loadMe(), st = m.state, w = h('div', {}, topbar(), title('Моя заявка'));
  if (m.user.is_admin) return h('div', {}, topbar(), notice('Вы администратор', 'Администраторы не подают заявки.'));
  const c = h('div', { class: 'card' }, h('div', { class: 'row-top' }, h('h3', {}, 'Статус'), pill(st)));
  if (st === 'created') c.append(h('p', { class: 'muted', style: 'margin-top:10px' }, m.retry_available ? 'Предыдущая заявка отклонена, но повторная подача уже открыта. Заполните анкету заново.' : 'Заявка ещё не отправлена.'));
  if (st === 'blocked') c.append(h('p', { class: 'muted', style: 'margin-top:10px' }, 'Подача заявки недоступна. Обратитесь к администрации.'));
  if (st === 'sended') c.append(h('p', { class: 'muted', style: 'margin-top:10px' }, 'Заявка рассматривается. Мы сообщим о решении в Telegram.'));
  if (m.reviewer) c.append(h('p', { class: 'small muted', style: 'margin-top:10px' }, 'Рассмотрел: ' + m.reviewer + (m.reviewed_at ? ' — ' + fmtDate(m.reviewed_at) : '')));
  if (m.comment && st !== 'applied') c.append(h('div', { class: 'err-box' }, m.comment));
  if (st === 'canceled') c.append(h('p', { class: 'muted small' }, 'Повторная подача станет доступна, если администрация разрешит новую попытку.'));
  w.append(c);
  if (st === 'created') w.append(h('button', { class: 'btn block', disabled: !m.applications_open, onclick: () => go('apply') }, m.applications_open ? (m.retry_available ? 'Подать заново' : 'Подать заявку') : 'Приём заявок закрыт'));
  if (st === 'applied') w.append(h('button', { class: 'btn block', onclick: e => busy(e.target, getInvite) }, 'Получить ссылку'));
  return w;
};

const draftKey = () => 'lp_draft_' + (ME.v ? ME.v.user.id : '');
const loadDraft = () => { try { return JSON.parse(localStorage.getItem(draftKey()) || '{}'); } catch (e) { return {}; } };
const saveDraft = a => { try { localStorage.setItem(draftKey(), JSON.stringify(a)); } catch (e) {} };
const clearDraft = () => { try { localStorage.removeItem(draftKey()); } catch (e) {} };

SCREENS.apply = async () => {
  if (!ME.v) await loadMe();
  if (ME.v.user.is_admin) return SCREENS.status();
  const d = await api('application');
  if (d.state !== 'created') return SCREENS.status();
  if (!d.open) return h('div', {}, topbar(), notice('Приём заявок закрыт', 'Загляните позже.'));
  const qs = d.questions; if (!qs.length) return h('div', {}, topbar(), notice('Анкета пока не настроена', 'Попробуйте позже.'));
  if (d.retry_available) clearDraft();
  const ans = Object.assign({}, d.answers || {}, loadDraft());
  for (const q of qs) {
    const kind = String(q.type || 'text').trim().toLowerCase();
    if (typeof ans[q.key] !== 'string' && typeof ans[q.key] !== 'number') delete ans[q.key];
    if (kind === 'choice' && !choiceOptions(q).includes(String(ans[q.key] || ''))) delete ans[q.key];
    if (typeof ans[q.key] === 'string' && /\[object (?:HTMLButtonElement|Object)\]/i.test(ans[q.key])) delete ans[q.key];
  }
  saveDraft(ans); let i = 0; const box = h('div');
  const valid = (q, v) => { v = (v == null ? '' : String(v)).trim(); if (!v) return false;
    const kind = String(q.type || 'text').trim().toLowerCase();
    if (kind === 'number') return /^[0-9]+$/.test(v); if (kind === 'nick') return /^[A-Za-z0-9_]{3,16}$/.test(v); if (kind === 'choice') return choiceOptions(q).includes(v); return true; };
  const hint = q => String(q.type || '').toLowerCase() === 'number' ? 'Только цифры' : String(q.type || '').toLowerCase() === 'nick' ? 'Ник: 3–16 символов, латиница, цифры и _' : '';
  function draw() {
    box.replaceChildren();
    if (i >= qs.length) {
      const err = h('div', { class: 'err-box', hidden: true });
      box.append(title('Проверьте заявку'), h('div', { class: 'card' }, qs.map(q => h('div', { class: 'qa' }, richText(q.text, 'q'), h('div', { class: 'pre' }, ans[q.key] || '—')))), err,
        h('div', { class: 'row' }, h('button', { class: 'btn soft', onclick: () => { i = qs.length - 1; draw(); } }, 'Назад'),
          h('button', { class: 'btn', onclick: e => busy(e.target, async () => { err.hidden = true;
            try { const r = await api('submit', { answers: ans }); clearDraft(); toast(r.message || 'Заявка отправлена'); await loadMe(); root('status'); }
            catch (x) { if (x.code === 'invalid') { err.textContent = x.message; err.hidden = false; } else throw x; } }) }, 'Отправить')));
      return;
    }
    const q = qs[i]; let input;
    const next = h('button', { class: 'btn', disabled: !valid(q, ans[q.key]), onclick: () => { i++; draw(); } }, i === qs.length - 1 ? 'К проверке' : 'Далее');
    const upd = v => { ans[q.key] = v; saveDraft(ans); next.disabled = !valid(q, v); };
    box.append(h('div', { class: 'muted small' }, `Вопрос ${i + 1} из ${qs.length}`), h('div', { class: 'progress' }, h('i', { style: `width:${Math.round(i / qs.length * 100)}%` })), richText(q.text, 'question-heading'));
    const kind = String(q.type || 'text').trim().toLowerCase();
    if (kind === 'choice') {
      box.setAttribute('role', 'radiogroup');
      box.setAttribute('aria-label', q.text || 'Варианты ответа');
      const choices = choiceOptions(q);
      if (!choices.length) box.append(h('div', { class: 'err-box' }, 'Для этого вопроса пока не настроены варианты ответа. Сообщите администрации.'));
      const opts = choices.map(label => {
        const selected = String(ans[q.key] || '') === label;
        const option = h('button', { type: 'button', role: 'radio', 'aria-checked': selected ? 'true' : 'false', class: 'choice' + (selected ? ' on' : ''), onclick: () => {
          upd(label);
          opts.forEach(o => { const active = o.dataset.choice === label; o.classList.toggle('on', active); o.setAttribute('aria-checked', active ? 'true' : 'false'); });
        } }, label);
        option.dataset.choice = label; return option;
      });
      box.append(...opts);
    }
    else { input = kind === 'text' ? h('textarea', { maxlength: 1500, value: ans[q.key] || '' }) : h('input', { maxlength: 40, inputmode: kind === 'number' ? 'numeric' : 'text', autocapitalize: 'off', autocomplete: 'off', value: ans[q.key] || '' });
      input.addEventListener('input', () => upd(input.value)); box.append(input); if (hint(q)) box.append(h('p', { class: 'muted small', style: 'margin-top:8px' }, hint(q))); }
    box.append(h('div', { class: 'row', style: 'margin-top:18px' }, i > 0 ? h('button', { class: 'btn soft', onclick: () => { i--; draw(); } }, 'Назад') : null, next));
  }
  draw(); return h('div', {}, topbar(), box);
};

SCREENS.build = async () => {
  const d = await api('build');
  return h('div', {}, topbar(), title('Сборка'), h('div', { class: 'card' }, h('p', { class: 'pre' }, d.question)),
    h('div', { class: 'col' }, h('button', { class: 'btn block', onclick: () => go('branch', { b: 'license' }) }, d.btn_license), h('button', { class: 'btn block ghost', onclick: () => go('branch', { b: 'pirate' }) }, d.btn_pirate),
      d.help_url ? h('button', { class: 'btn block soft', onclick: () => openUrl(d.help_url) }, d.btn_help) : null));
};
SCREENS.branch = async ({ b }) => {
  const d = await api('build'), x = d[b], c = h('div', { class: 'col' });
  if (b === 'pirate' && x.url) c.append(h('button', { class: 'btn block', onclick: () => openUrl(x.url) }, x.btn));
  if (x.files) c.append(h('button', { class: 'btn block ' + (b === 'pirate' && x.url ? 'ghost' : ''), onclick: e => busy(e.target, async () => { const r = await api('build_send', { branch: b }); toast(`Файлов отправлено в чат с ботом: ${r.sent}`); }) }, 'Получить файлы в чат'));
  if (d.help_url) c.append(h('button', { class: 'btn block soft', onclick: () => openUrl(d.help_url) }, d.btn_help));
  return h('div', {}, topbar(), title(b === 'license' ? d.btn_license : d.btn_pirate), h('div', { class: 'card' }, h('p', { class: 'pre' }, x.text)), c);
};

/* ---------- admin: queue / search / card ---------- */
const appItem = (it, extra) => h('div', { class: 'card click', onclick: () => go('card', { uid: it.uid }) }, h('div', { class: 'list-item' },
  h('div', { class: 'grow' }, h('h3', { class: 'ellipsis' }, it.name), h('p', { class: 'muted small' }, 'ID ' + it.uid + (it.created_at ? ' — ' + fmtDate(it.created_at) : '') + (it.locked_by ? ' — у ' + it.locked_by : ''))), extra || pill(it.state)));
SCREENS.queue = async () => {
  const [m, d] = await Promise.all([loadMe(), api('a_pending')]); renderTabs(); if (d.expired_count) toast(`Автоматически освобождено заявок: ${d.expired_count}`);
  return h('div', {}, topbar(h('button', { class: 'btn sm soft', onclick: show }, 'Обновить')), title('Заявки', d.items.length ? `На рассмотрении: ${d.items.length}` : 'Новых заявок нет'),
    d.items.length ? d.items.map(it => appItem(it, pill('sended'))) : notice('Всё разобрано', 'Когда придёт новая заявка, она появится здесь.'));
};
SCREENS.search = async () => {
  const out = h('div', { class:'search-results' }), inp = h('input', { placeholder: 'ID, @username или часть ника', enterkeyhint: 'search' });
  let timer = null, last = '';
  const run = async () => { const q = inp.value.trim(); if (q === last) return; last = q; try { const d = await api('a_search', { q }); if (d.expired_count) toast(`Автоматически освобождено заявок: ${d.expired_count}`); out.replaceChildren(...(d.items.length ? d.items.map(it => appItem(it)) : [notice(q ? 'Ничего не найдено' : 'Заявок пока нет')])); } catch(e) { toast(e.message,true); } };
  inp.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(run, 180); });
  inp.addEventListener('keydown', e => { if (e.key === 'Enter') { clearTimeout(timer); last=''; run(); } });
  await run();
  return h('div', {}, topbar(), title('Поиск заявок', 'Подсказки обновляются по мере ввода'), h('div', { class: 'search-input' }, inp), out);
};
SCREENS.card = async ({ uid }) => {
  const c = await api('a_card', { uid }), me = ME.v.user.id;
  if (c.lock_expired) toast('Истёк тайм-аут рассмотрения. Заявки автоматически освобождены.');
  if (c.lock_expires_at) { const wait=Math.max(0,c.lock_expires_at-Date.now()); if (wait<=4*60*60*1000) setTimeout(()=>{ const cur=nav.stack[nav.stack.length-1]; if(cur && cur.name==='card' && Number(cur.params.uid)===Number(uid)) toast('Время рассмотрения истекло. Заявка автоматически освобождена.'); },wait); }
  const act = (label, kind, fn, ask) => h('button', { class: 'btn ' + kind, onclick: e => busy(e.target, async () => { if (ask && !(await confirmSheet(ask[0], ask[1], label, kind))) return; await fn(); }) }, label);
  const done = (msg, to) => { toast(msg); loadMe().then(() => { to ? swap('card', { uid }) : back(); }); };
  const actions = h('div', { class: 'col', style: 'margin-top:6px' });
  if (c.state === 'sended') {
    actions.append(act('Одобрить', 'ok', async () => { const r = await api('a_approve', { uid }); done('Заявка одобрена' + (r.rcon ? ' — RCON: ' + r.rcon : '')); }, ['Одобрить заявку?', c.name]));
    actions.append(h('button', { class: 'btn bad', onclick: () => declineSheet(uid, c.name, () => done('Заявка отклонена')) }, 'Отклонить'));
  }
  if (c.state === 'applied') actions.append(act('Повторно отправить ссылку', '', async () => { await api('a_resend', { uid }); toast('Новая ссылка отправлена пользователю'); }, ['Создать и отправить новую ссылку?', 'Пользователь получит её в чате с ботом.']));
  if (c.state === 'canceled' && !c.blacklisted) actions.append(act('Дать ещё одну попытку', '', async () => { await api('a_retry', { uid }); done('Повторная подача разрешена', true); }, ['Разрешить повторную подачу?', 'Прошлые ответы будут очищены.']));
  return h('div', {}, topbar(pill(c.state)), title(c.name, 'ID ' + c.uid + (c.username ? ' — @' + c.username : '')),
    c.locked_by ? h('div', { class: 'err-box' }, 'Заявку удерживает: ' + c.locked_by) : null,
    h('div', { class: 'card' }, c.answers.map(a => h('div', { class: 'qa' }, richText(a.q, 'q'), h('div', { class: 'pre' }, a.a))),
      c.reviewer ? h('p', { class: 'small muted', style: 'margin-top:10px' }, 'Рассмотрел: ' + c.reviewer + (c.reviewed_at ? ' — ' + fmtDate(c.reviewed_at) : '')) : null,
      c.comment ? h('p', { class: 'small', style: 'margin-top:6px;color:var(--bad)' }, c.comment) : null),
    h('a', { class: 'btn soft block', style: 'margin-bottom:10px', href: 'tg://user?id=' + c.uid }, 'Открыть профиль'), actions);
};
async function declineSheet(uid, name, onDone) {
  const tpl = (await api('m_templates').catch(() => ({ items: [] }))).items, reason = h('textarea', { placeholder: 'Причина отказа', maxlength: 1000 }), fin = h('input', { type: 'checkbox' });
  await sheet(close => {
    const send = (payload, btn) => busy(btn, async () => { await api('a_decline', Object.assign({ uid, final: fin.checked }, payload)); close(true); onDone(); });
    return [h('h3', {}, 'Отклонить: ' + name), tpl.length ? h('label', { class: 'f' }, 'Шаблоны') : null,
      ...tpl.map(t => h('button', { class: 'choice', onclick: e => send({ template_id: t.id }, e.currentTarget) }, t.text)),
      h('label', { class: 'f' }, 'Своя причина'), reason,
      h('label', { class: 'row', style: 'margin:12px 0;align-items:center;gap:10px;flex-wrap:nowrap' }, fin, h('span', { class: 'small' }, 'Окончательный отказ (повтор невозможен)')),
      h('div', { class: 'row' }, h('button', { class: 'btn bad', onclick: e => { if (!reason.value.trim()) return toast('Укажите причину', true); send({ reason: reason.value }, e.currentTarget); } }, 'Отклонить'), h('button', { class: 'btn soft', onclick: () => close(false) }, 'Отмена'))];
  });
}

/* ---------- admin: management (main admins) ---------- */
const MANAGE = [['settings', 'Настройки', 'Приём заявок, приглашения, RCON'], ['questions', 'Вопросы анкеты', 'Добавить, изменить, удалить'], ['texts', 'Тексты бота', 'Приветствие, «О сервере» и др.'],
  ['features', 'Дополнительные настройки', 'Мини-приложение, видео, триггеры и другие функции'], ['templates', 'Шаблоны отказа', 'Быстрые причины отклонения'], ['blacklist', 'Чёрный список', 'Блокировка пользователей'], ['admins', 'Администраторы', 'Выдача и снятие прав'], ['log', 'Недавние действия', 'Журнал решений']];
SCREENS.manage = async () => {
  if (!ME.v) await loadMe();
  if (!ME.v.user.is_main) return h('div', {}, topbar(), title('Управление'), notice('Только для главных администраторов', 'Вы можете рассматривать заявки на вкладке «Заявки».'));
  return h('div', {}, topbar(), title('Управление'), MANAGE.map(([id, t, s]) => h('div', { class: 'card click', onclick: () => go('m_' + id) }, h('div', { class: 'list-item' }, h('div', {}, h('h3', {}, t), h('p', { class: 'muted small' }, s)), h('span', { class: 'muted' }, '›')))),
    h('p', { class: 'muted small', style: 'margin-top:14px' }, 'Файлы сборки, видео, триггеры группы и переключатель мини-приложения настраиваются в админ-панели бота.'));
};
const sw = (checked, onchange) => { const i = h('input', { type: 'checkbox', checked: checked || null, role: 'switch' }); i.checked = !!checked; i.addEventListener('change', () => onchange(i)); return h('label', { class: 'switch' }, i, h('i')); };
SCREENS.m_settings = async () => {
  const s = await api('m_settings'), body = h('div');
  const row = (t, sub, key, val) => h('div', { class: 'card' }, h('div', { class: 'list-item' }, h('div', { class: 'grow' }, h('h3', {}, t), h('p', { class: 'muted small' }, sub)),
    sw(val, async i => { try { await api('m_set', { key, value: i.checked }); toast('Сохранено'); } catch (e) { i.checked = !i.checked; toast(e.message, true); } })));
  body.append(topbar(), title('Настройки'), row('Приём заявок', 'Если выключить, пользователи не смогут подать заявку', 'applications_open', s.applications_open),
    row('Ссылки-приглашения', s.invite.chat_id ? 'Чат: ' + s.invite.chat_id : 'ID чата задаётся в панели бота', 'invite_enabled', s.invite.enabled),
    row('Автоодобрение вступления', 'Заявки на вступление по ссылке одобряются автоматически', 'invite_auto', s.invite.auto), row('RCON (вайтлист)', 'Добавлять ник в вайтлист при одобрении', 'rcon_enabled', s.rcon_enabled));
  const lock = h('input', { type:'number', min:1, max:240, value:s.lock_minutes || 15 });
  const rules = h('input', { type:'url', placeholder:'https://...', value:s.rules_url || '' });
  body.append(h('div',{class:'card col'},h('h3',{},'Автоматическая блокировка рассмотрения'),h('p',{class:'muted small'},'При открытии заявка автоматически закрепляется за администратором. Если он не вынес решение, блокировка снимается по таймеру.'),h('label',{class:'f'},'Тайм-аут, минут'),lock,h('button',{class:'btn block',onclick:e=>busy(e.target,async()=>{await api('m_set',{key:'review_lock_minutes',value:lock.value});toast('Тайм-аут сохранён');})},'Сохранить тайм-аут')),
    h('div',{class:'card col'},h('h3',{},'Правила сервера'),h('p',{class:'muted small'},'Ссылка появится в разделе «О сервере».'),rules,h('button',{class:'btn block',onclick:e=>busy(e.target,async()=>{await api('m_set',{key:'rules_url',value:rules.value});toast('Ссылка сохранена');})},'Сохранить ссылку')));
  return body;
};
SCREENS.m_features = async () => {
  const d=await api('m_feature_settings');
  const groups=d.groups.map(g=>h('section',{class:'feature-settings'},title(g.title),g.items.map(item=>{
    const save=async value=>{await api('m_feature_save',{key:item.key,value});toast('Настройка сохранена');};
    if(item.kind==='bool') return h('div',{class:'card list-item'},h('div',{class:'grow'},h('h3',{},item.label)),sw(!!item.value,async input=>{try{await save(input.checked);}catch(e){input.checked=!input.checked;toast(e.message,true);}}));
    if(item.kind==='choice') {const select=h('select',{},Object.entries(item.choices||{}).map(([v,l])=>h('option',{value:v,selected:v===item.value||null},l)));return h('div',{class:'card col'},h('label',{class:'f'},item.label),select,h('button',{class:'btn block',onclick:e=>busy(e.target,()=>save(select.value))},'Сохранить'));}
    const input=item.kind==='lines'?h('textarea',{value:Array.isArray(item.value)?item.value.join('\n'):''}):h('input',{type:item.kind==='int'?'number':item.kind==='url'?'url':'text',value:item.value==null?'':item.value,min:item.min,max:item.max});
    return h('div',{class:'card col'},h('label',{class:'f'},item.label),input,h('button',{class:'btn block',onclick:e=>busy(e.target,()=>save(item.kind==='lines'?input.value.split('\n'):input.value))},'Сохранить'));
  })));
  return h('div',{},topbar(),title('Дополнительные настройки','Доступные параметры функций бота'),groups);
};
SCREENS.m_questions = async () => {
  const d = await api('m_questions');
  return h('div', {}, topbar(h('button', { class: 'btn sm', onclick: () => go('m_qedit', { q: null }) }, 'Добавить')), title('Вопросы анкеты'),
    d.items.map(q => h('div', { class: 'card click', onclick: () => go('m_qedit', { q }) }, h('div', { class: 'list-item' }, h('div', { class: 'grow' }, richText(q.text), h('p', { class: 'muted small' }, q.key + ' / ' + q.type)), h('span', { class: 'muted' }, '›')))));
};
SCREENS.m_qedit = async ({ q }) => {
  const isNew = !q; q = q || { key: '', text: '', display: 'Ответ: {answer}', type: 'text', choices: [] };
  const key = h('input', { value: q.key, disabled: !isNew, maxlength: 40, placeholder: 'например: age' }), text = h('textarea', { value: q.text, maxlength: 500 }), disp = h('textarea', { value: q.display, maxlength: 500 });
  const type = h('select', {}, [['text', 'Текст'], ['number', 'Число'], ['nick', 'Ник Minecraft'], ['choice', 'Выбор из вариантов']].map(([v, l]) => h('option', { value: v, selected: v === q.type || null }, l)));
  const ch = h('textarea', { placeholder: 'Каждый вариант с новой строки' }); ch.value = q.choices.join('\n');
  const chBox = h('div', {}, h('label', { class: 'f' }, 'Варианты'), ch); const sync = () => { chBox.hidden = type.value !== 'choice'; }; type.addEventListener('change', sync); sync();
  const save = h('button', { class: 'btn', onclick: e => busy(e.target, async () => { await api('m_q_save', { key: key.value.trim(), text: text.value, display: disp.value, type: type.value, choices: ch.value.split('\n') }); toast('Сохранено'); back(); }) }, 'Сохранить');
  const del = isNew ? null : h('button', { class: 'btn bad', onclick: e => busy(e.target, async () => { if (await confirmSheet('Удалить вопрос?', q.text, 'Удалить', 'bad')) { await api('m_q_delete', { key: q.key }); toast('Удалено'); back(); } }) }, 'Удалить');
  return h('div', {}, topbar(), title(isNew ? 'Новый вопрос' : 'Вопрос'), h('label', { class: 'f' }, 'Ключ'), key, h('label', { class: 'f' }, 'Текст вопроса'), editorToolbar(text), text,
    h('label', { class: 'f' }, 'Как показывать (используйте {answer})'), editorToolbar(disp), disp, h('label', { class: 'f' }, 'Тип'), type, chBox, h('div', { class: 'row', style: 'margin-top:18px' }, save, del));
};
SCREENS.m_texts = async () => { const d = await api('m_texts');
  return h('div', {}, topbar(), title('Тексты бота'), d.items.map(t => h('div', { class: 'card click', onclick: () => go('m_tedit', { t }) }, h('h3', {}, t.title), h('p', { class: 'muted small ellipsis' }, t.text)))); };
SCREENS.m_tedit = async ({ t }) => { const ta = h('textarea', { style: 'min-height:220px', maxlength: 3500 }); ta.value = t.text;
  return h('div', {}, topbar(), title(t.title, 'Ключ: ' + t.key + '. Поддерживаются HTML-теги b, i, u, code и a.'), editorToolbar(ta), ta,
    h('button', { class: 'btn block', style: 'margin-top:14px', onclick: e => busy(e.target, async () => { await api('m_text_save', { key: t.key, text: ta.value }); toast('Сохранено'); back(); }) }, 'Сохранить')); };
SCREENS.m_templates = async () => { const d = await api('m_templates'), inp = h('textarea', { placeholder: 'Текст нового шаблона', maxlength: 1000, style: 'min-height:80px' });
  return h('div', {}, topbar(), title('Шаблоны отказа'), h('div', { class: 'card' }, inp, h('button', { class: 'btn block', style: 'margin-top:10px', onclick: e => busy(e.target, async () => { await api('m_tpl_add', { text: inp.value }); show(); }) }, 'Добавить')),
    d.items.map(t => h('div', { class: 'card' }, h('div', { class: 'list-item' }, h('p', { class: 'grow pre' }, t.text), h('button', { class: 'btn sm bad', onclick: e => busy(e.target, async () => { if (await confirmSheet('Удалить шаблон?', t.text, 'Удалить', 'bad')) { await api('m_tpl_delete', { id: t.id }); show(); } }) }, 'Удалить'))))); };
SCREENS.m_blacklist = async () => { const d = await api('m_blacklist'), u = h('input', { placeholder: 'ID или @username' }), r = h('input', { placeholder: 'Причина', maxlength: 500 });
  return h('div', {}, topbar(), title('Чёрный список'), h('div', { class: 'card col' }, u, r, h('button', { class: 'btn', onclick: e => busy(e.target, async () => { await api('m_bl_add', { user: u.value, reason: r.value }); show(); }) }, 'Добавить')),
    d.items.length ? d.items.map(b => h('div', { class: 'card' }, h('div', { class: 'list-item' }, h('div', { class: 'grow' }, h('h3', {}, b.name), h('p', { class: 'muted small' }, 'ID ' + b.id + ' — ' + b.reason)),
      h('button', { class: 'btn sm soft', onclick: e => busy(e.target, async () => { if (await confirmSheet('Убрать из списка?', b.name, 'Убрать')) { await api('m_bl_remove', { id: b.id }); show(); } }) }, 'Убрать')))) : notice('Список пуст')); };
SCREENS.m_admins = async () => { const d = await api('m_admins'), inp = h('input', { placeholder: 'Telegram ID', inputmode: 'numeric' });
  return h('div', {}, topbar(), title('Администраторы'), h('div', { class: 'card' }, inp, h('button', { class: 'btn block', style: 'margin-top:10px', onclick: e => busy(e.target, async () => { await api('m_admin_add', { id: inp.value }); show(); }) }, 'Добавить')),
    d.items.map(a => h('div', { class: 'card' }, h('div', { class: 'list-item' }, h('div', { class: 'grow' }, h('h3', {}, a.name), h('p', { class: 'muted small' }, 'ID ' + a.id + (a.main ? ' — главный' : ''))),
      a.main ? null : h('button', { class: 'btn sm bad', onclick: e => busy(e.target, async () => { if (await confirmSheet('Удалить администратора?', a.name, 'Удалить', 'bad')) { await api('m_admin_remove', { id: a.id }); show(); } }) }, 'Удалить'))))); };
SCREENS.m_log = async ({ page }) => { page = page || 0; const d = await api('m_log', { page }), pages = Math.max(1, Math.ceil(d.total / d.size));
  return h('div', {}, topbar(), title('Недавние действия', 'Всего записей: ' + d.total), d.items.map(l => h('div', { class: 'card' }, h('p', {}, h('b', {}, l.admin), ' ' + l.action + (l.target ? ' — ' + l.target : '')), l.details ? h('p', { class: 'muted small pre' }, l.details) : null, h('p', { class: 'muted small' }, fmtDate(l.at)))),
    pages > 1 ? h('div', { class: 'row', style: 'justify-content:center' }, h('button', { class: 'btn sm soft', disabled: page <= 0, onclick: () => swap('m_log', { page: page - 1 }) }, '‹'), h('span', { class: 'pill' }, `${page + 1} / ${pages}`), h('button', { class: 'btn sm soft', disabled: page + 1 >= pages, onclick: () => swap('m_log', { page: page + 1 }) }, '›')) : null); };

/* ---------- boot ---------- */
(async function boot() {
  try {
    const m = await loadMe();
    const prior = localStorage.getItem('lp_last_application_state');
    if (!m.user.is_admin && (['applied','canceled_final'].includes(m.state) || (m.retry_available && prior !== 'created')) && prior !== m.state) {
      const message = m.state === 'applied' ? 'Ваша заявка одобрена.' : (m.state === 'canceled_final' ? 'По вашей заявке вынесен окончательный отказ.' : 'Ваша заявка отклонена. Повторная подача уже доступна.');
      setTimeout(() => sheet(close => [h('h3',{},m.state === 'applied' ? 'Заявка одобрена' : 'Решение по заявке'), h('p',{class:'muted pre'},message), h('button',{class:'btn block',onclick:()=>close(true)},'Понятно')]), 80);
    }
    if (!m.user.is_admin) localStorage.setItem('lp_last_application_state', m.state);
    root(m.user.is_admin ? 'queue' : 'home');
  } catch (e) { $app.replaceChildren(appScreen(errorScreen(e))); }
})();
