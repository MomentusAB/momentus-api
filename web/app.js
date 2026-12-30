/* Momentus – mobile web app. Vanilla JS, no build step.
   Talks to the FastAPI backend under /api on the same origin. */

'use strict';

const APP_VERSION = '2026-12-30e';   // visas på inloggningssidan och under Mer

// ---------------------------------------------------------------- helpers

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const today = () => new Date().toISOString().slice(0, 10);
const shortDate = (iso) => (iso ? String(iso).slice(0, 16).replace('T', ' ') : '');
// Sorterar "A2" före "A10" och "B1" efter "A10" - för hyllplatser.
const naturalCompare = (a, b) => String(a).localeCompare(String(b), 'sv', { numeric: true, sensitivity: 'base' });
const fmtMoney = (n) => n.toLocaleString('sv-SE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const ICONS = {
  box: '<svg viewBox="0 0 24 24"><path d="M21 8 12 3 3 8v8l9 5 9-5V8z"/><path d="M3 8l9 5 9-5M12 13v8"/></svg>',
  scan: '<svg viewBox="0 0 24 24"><path d="M4 7V4h3M17 4h3v3M20 17v3h-3M7 20H4v-3"/><path d="M7 9v6M10 9v6M13 9v6M17 9v6"/></svg>',
  hash: '<svg viewBox="0 0 24 24"><path d="M5 9h14M5 15h14M10 4 8 20M16 4l-2 16"/></svg>',
  more: '<svg viewBox="0 0 24 24"><circle cx="5" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="19" cy="12" r="1.5"/></svg>',
  back: '<svg viewBox="0 0 24 24"><path d="m15 18-6-6 6-6"/></svg>',
  plus: '<svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>',
  chev: '<svg viewBox="0 0 24 24"><path d="m9 6 6 6-6 6"/></svg>',
  filter: '<svg viewBox="0 0 24 24"><path d="M4 6h16M7 12h10M10 18h4"/></svg>',
  menu: '<svg viewBox="0 0 24 24"><circle cx="12" cy="5" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="12" cy="19" r="1.5"/></svg>',
  refresh: '<svg viewBox="0 0 24 24"><path d="M20 12a8 8 0 1 1-2.3-5.7"/><path d="M20 4v5h-5"/></svg>',
  check: '<svg viewBox="0 0 24 24"><path d="m5 12 5 5L20 7"/></svg>',
  undo: '<svg viewBox="0 0 24 24"><path d="M9 14 4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/></svg>',
  camera: '<svg viewBox="0 0 24 24"><path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/></svg>',
  clipboard: '<svg viewBox="0 0 24 24"><path d="M9 4h6v3H9z"/><path d="M15 5h3v15H6V5h3"/><path d="m8.5 13 2.5 2.5 4.5-5"/></svg>',
};

let toastTimer;
function toast(msg, isError = false) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast' + (isError ? ' err' : '');
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, isError ? 4000 : 2200);
}

function haptic(ok) {
  if (navigator.vibrate) navigator.vibrate(ok ? 40 : [60, 40, 60]);
}

// ---------------------------------------------------------------- API

const API = {
  base: '/api',
  token: localStorage.getItem('momentus.token'),

  async req(method, path, { query, body, raw } = {}) {
    let url = this.base + path;
    // Listor och sökningar gäller båda lagren ("all"). Anrop som rör EN artikel
    // skickar med artikelns eget lager (query.warehouse) - id är bara unikt inom ett lager.
    const q = Object.entries({ warehouse: App.warehouse, ...(query || {}) }).filter(([, v]) => v !== undefined && v !== null && v !== '');
    if (q.length) url += '?' + new URLSearchParams(q).toString();
    const headers = { Accept: 'application/json' };
    if (this.token) headers.Authorization = 'Bearer ' + this.token;
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    let res;
    try {
      res = await fetch(url, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined });
    } catch {
      throw { status: 0, message: t('net.offline') };
    }
    if (res.status === 401 && !path.startsWith('/auth/login')) {
      App.clearSession();
      throw { status: 401, message: t('net.unauthorized') };
    }
    if (!res.ok) {
      let message = 'HTTP ' + res.status;
      try { message = (await res.json()).detail || message; } catch { /* ignore */ }
      throw { status: res.status, message };
    }
    if (raw) return res;
    if (res.status === 204) return null;
    return res.json();
  },
  get: (p, query) => API.req('GET', p, { query }),
  post: (p, body, query) => API.req('POST', p, { body, query }),
  put: (p, body, query) => API.req('PUT', p, { body, query }),
  del: (p, query) => API.req('DELETE', p, { query }),
};

// ---------------------------------------------------------------- app state & routing

const App = {
  user: null,
  meta: null,
  route: '',
  // Lager och Gamla lagret visas i en och samma lista, som i skrivbordsprogrammet.
  warehouse: 'all',
  filters: { search: '', main_category: '', vehicle_brand: '', shelf_location: '', in_stock: false, sort: 'product_name', desc: false, grouped: true },
  scan: { mode: 'lookup', qty: 1, lastItem: null, lastTx: null, status: '' },
  itemsCache: null,

  async init() {
    window.addEventListener('hashchange', () => this.navigate());
    if (API.token) {
      try {
        const saved = JSON.parse(localStorage.getItem('momentus.user') || 'null');
        this.user = saved;
        this.user = await API.get('/auth/me');
        localStorage.setItem('momentus.user', JSON.stringify(this.user));
        await this.loadMeta();
      } catch (e) {
        if (e.status === 401) { this.clearSession(); }
      }
    }
    this.navigate();
  },

  async loadMeta() {
    try { this.meta = await API.get('/meta'); } catch { /* shown on use */ }
  },

  async login(username, password) {
    const r = await API.req('POST', '/auth/login', { body: { username, password, device_name: navigator.userAgent.slice(0, 80) } });
    API.token = r.token;
    localStorage.setItem('momentus.token', r.token);
    localStorage.setItem('momentus.user', JSON.stringify(r.user));
    this.user = r.user;
    await this.loadMeta();
  },

  async logout() {
    try { await API.post('/auth/logout'); } catch { /* ignore */ }
    this.clearSession();
  },

  clearSession() {
    API.token = null;
    this.user = null;
    this.meta = null;
    localStorage.removeItem('momentus.token');
    localStorage.removeItem('momentus.user');
    Scanner.stop();
    location.hash = '#/login';
    this.navigate();
  },

  navigate() {
    const hash = location.hash || '#/inventory';
    if (!this.user) { render(LoginScreen()); return; }
    if (hash === '#/login') { location.hash = '#/inventory'; return; }
    const parts = hash.slice(2).split('/');
    this.route = hash;
    Scanner.stop();
    if (parts[0] === 'inventory') InventoryScreen.render();
    else if (parts[0] === 'item') ItemScreen.render(parts[1], Number(parts[2]));
    else if (parts[0] === 'scan') ScanScreen.render();
    else if (parts[0] === 'count') CountScreen.render();
    else if (parts[0] === 'more' && parts[1] === 'transactions') TransactionsScreen.render();
    else if (parts[0] === 'more' && parts[1] === 'duplicates') DuplicatesScreen.render();
    else if (parts[0] === 'more' && parts[1] === 'export') ExportScreen.render();
    else if (parts[0] === 'more') MoreScreen.render();
    else { location.hash = '#/inventory'; }
  },
};

function render(html) {
  $('#app').innerHTML = html;
  window.scrollTo(0, 0);
}

function topbar(title, { back, actions = '' } = {}) {
  return `<header class="topbar">
    ${back ? `<button class="icon-btn" data-nav="${esc(back)}" aria-label="${esc(t('back'))}">${ICONS.back}</button>` : ''}
    <h1>${esc(title)}</h1>${actions}
  </header>`;
}

function tabbar(active) {
  const tabs = [['inventory', 'tab.inventory', ICONS.box], ['scan', 'tab.scan', ICONS.scan], ['count', 'tab.count', ICONS.clipboard], ['more', 'tab.more', ICONS.more]];
  return `<nav class="tabbar">${tabs.map(([id, key, icon]) =>
    `<button class="${active === id ? 'active' : ''}" data-nav="#/${id}">${icon}<span>${esc(t(key))}</span></button>`).join('')}</nav>`;
}

// Hjälpare för artiklar från två lager: nyckel som är unik över båda, länken
// till artikeln och lagret som frågeparameter.
const itemKey = (it) => `${it.warehouse}:${it.id}`;
const itemNav = (wh, id) => `#/item/${wh}/${id}`;
const whQ = (it) => ({ warehouse: it.warehouse });

// <option>-raderna för huvudkategori, grupperade per fordonstyp (Lastbil,
// Trailer, Bil, Allmänt) i samma ordning som i skrivbordsprogrammet.
function catOptions(selected) {
  const m = App.meta || { main_categories: {}, vehicle_types: {} };
  const keys = Object.keys(m.main_categories);
  const types = Object.keys(m.vehicle_types || {});
  const opt = (k) => `<option value="${k}" ${selected === k ? 'selected' : ''}>${esc(m.main_categories[k])}</option>`;
  if (!types.length) return keys.map(opt).join('');
  return types.map((ty) => `<optgroup label="${esc(m.vehicle_types[ty])}">${keys.filter((k) => k.charAt(0) === ty).map(opt).join('')}</optgroup>`).join('');
}

// Global click delegation for navigation
document.addEventListener('click', (e) => {
  const nav = e.target.closest('[data-nav]');
  if (nav) { e.preventDefault(); location.hash = nav.dataset.nav; }
});

// ---------------------------------------------------------------- modal

function openModal(html) {
  closeModal();
  const bg = document.createElement('div');
  bg.className = 'modal-bg';
  bg.innerHTML = `<div class="modal">${html}</div>`;
  bg.addEventListener('click', (e) => { if (e.target === bg) closeModal(); });
  document.body.appendChild(bg);
  document.body.classList.add('modal-open');
  return bg;
}
function closeModal() { $$('.modal-bg').forEach((m) => m.remove()); document.body.classList.remove('modal-open'); }

function confirmDialog(title, message, okLabel, danger = true) {
  return new Promise((resolve) => {
    const bg = openModal(`
      <div class="content">
        <div class="card"><div class="row" style="flex-direction:column;align-items:flex-start;gap:6px">
          <b>${esc(title)}</b>${message ? `<div class="muted small" style="white-space:pre-line">${esc(message)}</div>` : ''}
        </div></div>
        <button class="btn ${danger ? 'danger' : 'primary'}" id="cf-ok">${esc(okLabel)}</button>
        <button class="btn ghost" id="cf-cancel">${esc(t('cancel'))}</button>
      </div>`);
    $('#cf-ok', bg).onclick = () => { closeModal(); resolve(true); };
    $('#cf-cancel', bg).onclick = () => { closeModal(); resolve(false); };
  });
}

// ---------------------------------------------------------------- login

function LoginScreen() {
  setTimeout(() => {
    const form = $('#login-form');
    if (!form) return;
    $$('[data-lang]').forEach((b) => b.onclick = () => { I18N.set(b.dataset.lang); render(LoginScreen()); });
    form.onsubmit = async (e) => {
      e.preventDefault();
      const btn = $('#login-btn'); btn.disabled = true;
      try {
        await App.login($('#login-user').value.trim(), $('#login-pass').value);
        location.hash = '#/inventory';
        App.navigate();
      } catch (err) {
        toast(err.message || t('login.failed'), true);
        btn.disabled = false;
      }
    };
  }, 0);
  return `<div class="screen no-tabs"><form class="login" id="login-form">
    <div class="brand"><img src="icons/icon-192.png" alt=""><h1>${esc(t('app.name'))}</h1></div>
    <div class="card">
      <div class="field"><label for="login-user">${esc(t('login.username'))}</label>
        <input id="login-user" autocomplete="username" autocapitalize="none" autocorrect="off" required></div>
      <div class="field"><label for="login-pass">${esc(t('login.password'))}</label>
        <input id="login-pass" type="password" autocomplete="current-password" required></div>
    </div>
    <button class="btn primary big" id="login-btn">${esc(t('login.button'))}</button>
    <div class="lang"><div class="segmented" style="width:220px">
      <button type="button" data-lang="sv" class="${I18N.lang === 'sv' ? 'active' : ''}">Svenska</button>
      <button type="button" data-lang="en" class="${I18N.lang === 'en' ? 'active' : ''}">English</button>
    </div></div>
    ${installHint()}
    <div class="muted small" style="text-align:center">v${APP_VERSION}</div>
  </form></div>`;
}

function installHint() {
  const standalone = window.navigator.standalone === true || matchMedia('(display-mode: standalone)').matches;
  if (standalone || localStorage.getItem('momentus.hideInstall')) return '';
  const ios = /iphone|ipad|ipod/i.test(navigator.userAgent);
  setTimeout(() => { const b = $('#hide-install'); if (b) b.onclick = () => { localStorage.setItem('momentus.hideInstall', '1'); render(LoginScreen()); }; }, 0);
  return `<div class="hint"><b>${esc(t('install.title'))}</b><span>${esc(ios ? t('install.ios') : t('install.android'))}</span>
    <button type="button" class="btn ghost" id="hide-install" style="min-height:36px">${esc(t('install.dismiss'))}</button></div>`;
}

// ---------------------------------------------------------------- shared renderers

function itemRowHtml(item) {
  const shelf = (item.shelf_location || '').trim();
  return `<button class="row-btn item-row" data-nav="${itemNav(item.warehouse, item.id)}">
    <div class="main">
      <div class="name">${esc(item.product_name)}</div>
      <div class="meta">
        ${item.article_number ? `<span class="artno">${esc(item.article_number)}</span>` : ''}
        ${item.vehicle_brand ? `<span>${esc(item.vehicle_brand)}</span>` : ''}
        ${shelf ? `<span class="shelf-tag">${esc(shelf)}</span>` : ''}
        ${item.warehouse === 'legacy' ? `<span class="wh-tag">${esc(t('warehouse.legacy'))}</span>` : ''}
      </div>
    </div>
    <div class="qty ${item.quantity === 0 ? 'zero' : ''}">${item.quantity}${item.last_inventory_check === today() ? `<span class="chk">✓</span>` : ''}</div>
  </button>`;
}

// Samlar artiklar som delar minst ett OE-nummer (som i skrivbordsprogrammet).
// Ger en lista av grupper i samma ordning som artiklarna kom; en artikel utan
// OE-nummer, eller som är ensam om sina, blir en egen grupp.
function groupByOE(items) {
  const parent = items.map((_, i) => i);
  const root = (i) => { while (parent[i] !== i) { parent[i] = parent[parent[i]]; i = parent[i]; } return i; };
  const first = new Map();
  items.forEach((it, i) => {
    for (const key of it.oe_keys || []) {
      if (first.has(key)) { const a = root(i), b = root(first.get(key)); if (a !== b) parent[Math.max(a, b)] = Math.min(a, b); } else first.set(key, i);
    }
  });
  const groups = new Map();
  items.forEach((it, i) => { const r = root(i); if (!groups.has(r)) groups.set(r, []); groups.get(r).push(it); });
  return Array.from(groups.values());
}

function txRowHtml(tx, showItem) {
  const cls = tx.action_type === 'IN' ? 'in' : tx.action_type === 'OUT' ? 'out' : 'undo';
  const inner = `<div class="label">
      ${showItem ? `<div style="font-weight:600">${esc(tx.product_name || '#' + tx.item_id)}</div>` : ''}
      <div class="${showItem ? 'small muted' : ''}" style="${showItem ? '' : 'font-weight:600'}">${esc(t('tx.' + tx.action_type))}</div>
      <div class="small muted">${tx.qty_before} → ${tx.qty_after}</div>
    </div>
    <div style="text-align:right"><div class="delta ${cls}">${tx.qty_change > 0 ? '+' : ''}${tx.qty_change}</div><div class="small muted">${esc(shortDate(tx.created_at))}</div></div>`;
  return showItem
    ? `<button class="row-btn tx" data-nav="${itemNav(tx.warehouse, tx.item_id)}">${inner}</button>`
    : `<div class="row tx">${inner}</div>`;
}

function summaryText(summary) {
  const order = ['SEK', 'EUR', 'PLN'];
  const keys = order.filter((k) => summary.value_by_currency[k] != null).concat(Object.keys(summary.value_by_currency).filter((k) => !order.includes(k)));
  return keys.length ? keys.map((k) => `${fmtMoney(summary.value_by_currency[k])} ${k}`).join('  |  ') : '–';
}

// ---------------------------------------------------------------- inventory

const InventoryScreen = {
  data: null,
  loading: false,
  searchTimer: null,
  // Vilka grupper som är utfällda i listan ("m:<huvudkategori>" och
  // "s:<huvudkategori>|<underkategori>"). Allt är hopfällt från början,
  // som i skrivbordsprogrammet. Vid sökning visas alla träffar utfällda.
  open: new Set(),
  groupKeys: [],

  render() {
    const f = App.filters;
    const filterActive = f.main_category || f.vehicle_brand || f.shelf_location || f.in_stock;
    render(`<div class="screen">
      ${topbar(t('inventory.title'), { actions: `
        <button class="icon-btn ${filterActive ? 'badge' : ''}" id="inv-filter" aria-label="${esc(t('inventory.filter'))}">${ICONS.filter}</button>
        <button class="icon-btn" id="inv-add" aria-label="${esc(t('inventory.add'))}">${ICONS.plus}</button>` })}
      <div class="content">
        <div class="search"><input id="inv-search" type="search" placeholder="${esc(t('inventory.searchPrompt'))}" value="${esc(f.search)}" autocapitalize="none" autocorrect="off"></div>
        <div id="inv-list"><div class="empty">${esc(t('loading'))}</div></div>
      </div>
      ${tabbar('inventory')}
    </div>`);

    $('#inv-search').oninput = (e) => {
      App.filters.search = e.target.value;
      clearTimeout(this.searchTimer);
      this.searchTimer = setTimeout(() => this.load(), 300);
    };
    $('#inv-filter').onclick = () => this.openFilters();
    $('#inv-add').onclick = () => Editor.open(null, () => this.load());
    this.load();
  },

  async load() {
    if (!$('#inv-list')) return;
    try {
      const f = App.filters;
      this.data = await API.get('/items', { search: f.search, main_category: f.main_category, vehicle_brand: f.vehicle_brand, shelf_location: f.shelf_location, in_stock: f.in_stock ? true : undefined, sort: f.sort, desc: f.desc });
      App.itemsCache = this.data.items;
      this.renderList();
    } catch (e) { toast(e.message, true); }
  },

  renderList() {
    const el = $('#inv-list');
    if (!el || !this.data) return;
    const { items, summary } = this.data;
    let html = `<div class="card"><div class="summary">
      <span class="small muted">${esc(t('inventory.value'))}</span>
      <span class="big">${esc(summaryText(summary))}</span>
      <span class="small muted">${esc(t('inventory.count', summary.count))} · ${esc(t('inventory.totalQty', summary.total_qty))}</span>
    </div></div>`;
    if (!items.length) {
      html += `<div class="empty">${esc(t('inventory.empty'))}</div>`;
    } else if (App.filters.grouped) {
      // Huvudkategori -> underkategori -> artiklar, hopfällbart i två nivåer.
      const tree = new Map();
      for (const it of items) {
        if (!tree.has(it.main_label)) tree.set(it.main_label, new Map());
        const subs = tree.get(it.main_label);
        if (!subs.has(it.sub_label)) subs.set(it.sub_label, []);
        subs.get(it.sub_label).push(it);
      }
      const UNCAT = 'Okategoriserade';   // alltid sist, som i skrivbordsprogrammet
      // Fordonstyperna i skrivbordsprogrammets ordning (Lastbil, Trailer, Bil,
      // Allmänt), med en rubrik per typ. Rubriken "L5. BROMSSYSTEM" börjar på typen.
      const types = Object.keys((App.meta && App.meta.vehicle_types) || {});
      const typeOf = (label) => (types.includes(label.charAt(0)) ? label.charAt(0) : '');
      const rank = (label) => { const i = types.indexOf(label.charAt(0)); return i < 0 ? types.length : i; };
      const mains = Array.from(tree.keys()).filter((k) => k !== UNCAT).sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
      if (tree.has(UNCAT)) mains.push(UNCAT);
      let shownType = null;

      const searching = !!App.filters.search.trim();
      this.groupKeys = [];
      // Artiklarna i en lista, med de som delar OE-nummer samlade under en
      // rad som visar sammanlagt antal och fälls ut till de enskilda produkterna.
      const oeRows = (list) => groupByOE(list).map((g) => {
        if (g.length === 1) return itemRowHtml(g[0]);
        const key = 'o:' + g.map(itemKey).join('|');
        const isOpen = searching || this.open.has(key);
        const i = this.groupKeys.push(key) - 1;
        const total = g.reduce((n, it) => n + (it.quantity || 0), 0);
        return `<button class="row-btn item-row oe-toggle ${isOpen ? 'open' : ''}" data-gi="${i}" aria-expanded="${isOpen}">
          <div class="main">
            <div class="name">${esc(g[0].product_name)}</div>
            <div class="meta">${g[0].oe_first ? `<span class="artno">${esc(g[0].oe_first)}</span>` : ''}<span>${esc(t('inventory.products', g.length))}</span></div>
          </div>
          <div class="qty ${total === 0 ? 'zero' : ''}">${total}</div>
        </button>${isOpen ? `<div class="oe-items">${g.map(itemRowHtml).join('')}</div>` : ''}`;
      }).join('');
      const toggle = (key, cls, label, count, isOpen) => {
        const i = this.groupKeys.push(key) - 1;
        return `<button class="group-toggle ${cls} ${isOpen ? 'open' : ''}" data-gi="${i}" aria-expanded="${isOpen}">
          <span class="chev">${ICONS.chev}</span><span class="gt-label">${esc(label)}</span><span class="gt-count">${count}</span></button>`;
      };

      if (!searching) {
        html += `<div class="group-tools">
          <button class="btn ghost" id="inv-expand">${esc(t('inventory.expandAll'))}</button>
          <button class="btn ghost" id="inv-collapse">${esc(t('inventory.collapseAll'))}</button></div>`;
      }
      for (const main of mains) {
        const subs = tree.get(main);
        const mainKey = 'm:' + main;
        const mainOpen = searching || this.open.has(mainKey);
        const mainCount = Array.from(subs.values()).reduce((n, list) => n + list.length, 0);
        const ty = main === UNCAT ? '' : typeOf(main);
        if (ty && ty !== shownType) {
          shownType = ty;
          const inType = mains.filter((x) => x !== UNCAT && typeOf(x) === ty).reduce((n, x) => n + Array.from(tree.get(x).values()).reduce((a, l) => a + l.length, 0), 0);
          html += `<div class="section-title type-title">${esc(App.meta.vehicle_types[ty])} <span class="muted">· ${inType}</span></div>`;
        }
        html += toggle(mainKey, 'main', main, mainCount, mainOpen);
        if (!mainOpen) continue;
        for (const sub of Array.from(subs.keys()).sort()) {
          const subKey = 's:' + main + '|' + sub;
          const subOpen = searching || this.open.has(subKey);
          html += toggle(subKey, 'sub', sub, subs.get(sub).length, subOpen);
          if (subOpen) html += `<div class="card group-items">${oeRows(subs.get(sub))}</div>`;
        }
      }
    } else {
      html += `<div class="card">${items.map(itemRowHtml).join('')}</div>`;
    }
    el.innerHTML = html;

    $$('.group-toggle, .oe-toggle', el).forEach((b) => b.onclick = () => {
      const key = this.groupKeys[Number(b.dataset.gi)];
      if (this.open.has(key)) this.open.delete(key); else this.open.add(key);
      this.renderList();
    });
    const expand = $('#inv-expand', el);
    if (expand) expand.onclick = () => {
      for (const it of items) { this.open.add('m:' + it.main_label); this.open.add('s:' + it.main_label + '|' + it.sub_label); }
      this.renderList();
    };
    const collapse = $('#inv-collapse', el);
    if (collapse) collapse.onclick = () => { this.open.clear(); this.renderList(); };
  },

  openFilters() {
    const f = App.filters;
    const m = App.meta || { main_categories: {}, vehicle_brands: [] };
    const shelves = Array.from(new Set((App.itemsCache || []).map((i) => (i.shelf_location || '').trim()).filter(Boolean))).sort();
    const cats = Object.keys(m.main_categories);
    const sortOpts = [['product_name', 'inventory.sort.name'], ['shelf_location', 'inventory.sort.shelf'], ['quantity', 'inventory.sort.qty'], ['updated_at', 'inventory.sort.updated'], ['last_inventory_check', 'inventory.sort.inventoried']];
    const bg = openModal(`
      ${topbar(t('inventory.filter'))}
      <div class="content">
        <div class="card">
          <div class="field"><label>${esc(t('inventory.filter.category'))}</label>
            <select id="f-cat"><option value="">${esc(t('all'))}</option>${catOptions(f.main_category)}</select></div>
          <div class="field"><label>${esc(t('inventory.filter.brand'))}</label>
            <select id="f-brand"><option value="">${esc(t('all'))}</option>${m.vehicle_brands.map((b) => `<option ${f.vehicle_brand === b ? 'selected' : ''}>${esc(b)}</option>`).join('')}</select></div>
          <div class="field"><label>${esc(t('inventory.filter.shelf'))}</label>
            <select id="f-shelf"><option value="">${esc(t('all'))}</option>${shelves.map((s) => `<option ${f.shelf_location === s ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select></div>
        </div>
        <div class="card">
          <div class="field"><label>${esc(t('inventory.sort'))}</label>
            <select id="f-sort">${sortOpts.map(([v, k]) => `<option value="${v}" ${f.sort === v ? 'selected' : ''}>${esc(t(k))}</option>`).join('')}</select></div>
          <label class="field check"><span>${esc(t('inventory.filter.inStock'))}</span><input type="checkbox" id="f-instock" ${f.in_stock ? 'checked' : ''}></label>
          <label class="field check"><span>Z → A</span><input type="checkbox" id="f-desc" ${f.desc ? 'checked' : ''}></label>
          <label class="field check"><span>${esc(t('inventory.groupByCategory'))}</span><input type="checkbox" id="f-group" ${f.grouped ? 'checked' : ''}></label>
        </div>
        <button class="btn primary" id="f-apply">${esc(t('done'))}</button>
        <button class="btn ghost" id="f-clear">${esc(t('inventory.filter.clear'))}</button>
      </div>`);
    $('#f-apply', bg).onclick = () => {
      Object.assign(App.filters, { main_category: $('#f-cat', bg).value, vehicle_brand: $('#f-brand', bg).value, shelf_location: $('#f-shelf', bg).value, in_stock: $('#f-instock', bg).checked, sort: $('#f-sort', bg).value, desc: $('#f-desc', bg).checked, grouped: $('#f-group', bg).checked });
      closeModal(); this.render();
    };
    $('#f-clear', bg).onclick = () => {
      Object.assign(App.filters, { main_category: '', vehicle_brand: '', shelf_location: '', in_stock: false });
      closeModal(); this.render();
    };
  },
};

// ---------------------------------------------------------------- item detail

const ItemScreen = {
  item: null, history: [], txs: [], lastTx: null, status: '', statusCls: '', qty: 1,

  async render(wh, id) {
    this.wh = wh;
    this.lastTx = null; this.status = ''; this.qty = 1;
    render(`<div class="screen">${topbar('', { back: '#/inventory' })}<div class="content"><div class="empty">${esc(t('loading'))}</div></div>${tabbar('inventory')}</div>`);
    try {
      this.item = await API.get('/items/' + id, { warehouse: wh });
      await this.loadSide();
      this.draw();
    } catch (e) {
      $('.content').innerHTML = `<div class="empty">${esc(e.status === 404 ? t('item.notFound') : e.message)}</div>`;
    }
  },

  async loadSide() {
    const id = this.item.id;
    [this.history, this.txs] = await Promise.all([
      API.get(`/items/${id}/history`, whQ(this.item)).catch(() => []),
      API.get(`/items/${id}/transactions`, { limit: 50, ...whQ(this.item) }).catch(() => []),
    ]);
  },

  draw() {
    const it = this.item;
    const row = (label, value, mono) => value ? `<div class="row"><span class="label muted">${esc(label)}</span><span class="value ${mono ? 'mono' : ''}">${esc(value)}</span></div>` : '';
    const cost = it.unit_cost != null ? `${fmtMoney(it.unit_cost)} ${it.currency || ''}` : '';
    const invToday = it.last_inventory_check === today();
    render(`<div class="screen">
      ${topbar(it.product_name, { back: '#/inventory', actions: `<button class="icon-btn" id="it-menu">${ICONS.menu}</button>` })}
      <div class="content">
        <div class="card">
          <div class="stock"><span class="lbl">${esc(t('item.stock'))}</span><span class="n ${it.quantity === 0 ? 'zero' : ''}">${it.quantity}</span></div>
          <div class="row"><span class="label">${esc(t('item.qty'))}</span>
            <div class="stepper"><button id="q-minus">−</button><input id="q-val" type="number" inputmode="numeric" min="1" value="${this.qty}"><button id="q-plus">+</button></div></div>
          <div class="row btn-row">
            <button class="btn out" id="it-out" ${it.quantity < this.qty ? 'disabled' : ''}>− ${esc(t('item.out'))}</button>
            <button class="btn in" id="it-in">+ ${esc(t('item.in'))}</button>
          </div>
          ${this.status ? `<div class="status ${this.statusCls}"><span>${esc(this.status)}</span>${this.lastTx ? `<button class="btn ghost" id="it-undo" style="width:auto;min-height:36px">${ICONS.undo}${esc(t('item.undo'))}</button>` : ''}</div>` : ''}
          <div class="row"><button class="btn ${invToday ? '' : 'primary'}" id="it-inv" ${invToday ? 'disabled' : ''}>${ICONS.check}${esc(invToday ? t('item.inventoriedToday') : t('item.markInventoried'))}</button></div>
        </div>

        <div class="section-title">${esc(t('item.details'))}</div>
        <div class="card">
          ${row(t('field.articleNumber'), it.article_number, true)}
          ${it.shelf_location ? `<div class="row"><span class="label muted">${esc(t('field.shelf'))}</span><span class="shelf-tag" style="font-size:15px">${esc(it.shelf_location)}</span></div>` : ''}
          ${row(t('field.mainCategory'), it.main_label)}
          ${row(t('field.subCategory'), it.sub_label)}
          ${row(t('field.vehicleBrand'), it.vehicle_brand)}
          ${row(t('field.productBrand'), it.product_brand)}
          ${row(t('field.supplier'), it.supplier_name)}
          ${row(t('field.warehouse'), it.warehouse_name)}
          ${row(t('field.orgArticleNo'), it.org_article_no, true)}
          ${row(t('field.oem'), it.oem, true)}
          ${row(t('field.barcode'), it.barcode, true)}
          ${row(t('field.unitCost'), cost)}
          ${row(t('field.lastInventoried'), it.last_inventory_check)}
          ${row(t('field.updated'), shortDate(it.updated_at))}
          ${row(t('field.created'), shortDate(it.created_at))}
        </div>

        <div class="section-title">${esc(t('item.history'))}</div>
        <div class="card">${this.history.length ? this.history.map((h) => `
          <div class="row hist" data-hid="${h.id}"><div class="label">
            <div style="display:flex;justify-content:space-between"><span class="k">${esc(h.field_name)}</span><span class="d">${esc(shortDate(h.created_at))}</span></div>
            <div class="v"><span class="old">${esc(h.old_value || '–')}</span><span class="muted">→</span><span>${esc(h.new_value || '–')}</span></div>
          </div></div>`).join('') : `<div class="row muted">${esc(t('item.history.empty'))}</div>`}</div>

        <div class="section-title">${esc(t('item.transactions'))}</div>
        <div class="card">${this.txs.length ? this.txs.map((tx) => txRowHtml(tx, false)).join('') : `<div class="row muted">${esc(t('item.transactions.empty'))}</div>`}</div>
      </div>
      ${tabbar('inventory')}
    </div>`);

    const qv = $('#q-val');
    const setQty = (n) => { this.qty = Math.max(1, Math.min(9999, n || 1)); qv.value = this.qty; $('#it-out').disabled = it.quantity < this.qty; };
    $('#q-minus').onclick = () => setQty(this.qty - 1);
    $('#q-plus').onclick = () => setQty(this.qty + 1);
    qv.onchange = () => setQty(parseInt(qv.value, 10));
    $('#it-in').onclick = () => this.adjust(this.qty);
    $('#it-out').onclick = () => this.adjust(-this.qty);
    const undo = $('#it-undo'); if (undo) undo.onclick = () => this.undo();
    $('#it-inv').onclick = () => this.markInventoried();
    $('#it-menu').onclick = () => this.menu();
    $$('.hist').forEach((el) => {
      let timer;
      el.addEventListener('touchstart', () => { timer = setTimeout(() => this.deleteHistory(Number(el.dataset.hid)), 700); }, { passive: true });
      el.addEventListener('touchend', () => clearTimeout(timer));
      el.addEventListener('touchmove', () => clearTimeout(timer));
      el.addEventListener('contextmenu', (e) => { e.preventDefault(); this.deleteHistory(Number(el.dataset.hid)); });
    });
  },

  async adjust(delta) {
    try {
      const r = await API.post(`/items/${this.item.id}/adjust`, { delta, note: 'Scan' }, whQ(this.item));
      this.item = r.item; this.lastTx = r.transaction; this.status = r.message; this.statusCls = 'ok';
      haptic(true); await this.loadSide(); this.draw();
    } catch (e) { this.status = e.message; this.statusCls = 'err'; this.lastTx = null; haptic(false); this.draw(); }
  },

  async undo() {
    try {
      const r = await API.post(`/transactions/${this.lastTx.id}/undo`, undefined, whQ(this.item));
      this.item = r.item; this.lastTx = null; this.status = r.message; this.statusCls = 'ok';
      await this.loadSide(); this.draw();
    } catch (e) { toast(e.message, true); }
  },

  async markInventoried() {
    try {
      this.item = await API.post(`/items/${this.item.id}/inventoried`, undefined, { day: today(), ...whQ(this.item) });
      await this.loadSide(); this.draw();
    } catch (e) { toast(e.message, true); }
  },

  async deleteHistory(hid) {
    if (!await confirmDialog(t('item.deleteHistoryEntry'), '', t('delete'))) return;
    try { await API.del(`/history/${hid}`, whQ(this.item)); await this.loadSide(); this.draw(); } catch (e) { toast(e.message, true); }
  },

  menu() {
    const bg = openModal(`<div class="sheet-actions">
      <button class="btn" id="m-edit">${esc(t('edit'))}</button>
      <button class="btn danger" id="m-del">${esc(t('delete'))}</button>
      <button class="btn ghost" id="m-cancel">${esc(t('cancel'))}</button></div>`);
    $('#m-cancel', bg).onclick = closeModal;
    $('#m-edit', bg).onclick = () => { closeModal(); Editor.open(this.item, (saved) => { this.item = saved; this.loadSide().then(() => this.draw()); }); };
    $('#m-del', bg).onclick = async () => {
      closeModal();
      if (!await confirmDialog(t('item.delete.confirm'), `${this.item.product_name}\n${this.item.article_number || ''}`, t('delete'))) return;
      try { await API.del(`/items/${this.item.id}`, whQ(this.item)); toast(t('done')); location.hash = '#/inventory'; } catch (e) { toast(e.message, true); }
    };
  },
};

// ---------------------------------------------------------------- editor

const Editor = {
  open(item, onSaved) {
    const m = App.meta;
    if (!m) { toast(t('net.offline'), true); return; }
    const isNew = !item;
    const v = item || { currency: 'SEK', quantity: 0 };
    // Kategorin som gäller för artikeln (ur artikelnumret, annars den sparade).
    const catKey = item && m.main_categories[item.category_k] ? item.category_k : '';
    let uu = item ? (item.category_uu || '') : '';
    const cats = Object.keys(m.main_categories);

    // Leverantören väljs för sig (styr bokstäverna i artikelnumret). Den
    // påverkar inte "Märke Produkt", som är produktens eget märke.
    const suppliers = m.suppliers || [];
    const supplierCode = item ? (item.supplier_code || '') : ((suppliers[0] || {}).code || '');

    // Fordonsmärke: ett märke som artikeln primärt är till för, och de
    // märken den även kan passa. Vilka som går att välja styrs av fordonstypen
    // (första bokstaven i huvudkategorin): bilmärken för Bil o.s.v.
    const byType = m.vehicle_brands_by_type || {};
    let brandPrimary = (v.vehicle_brand_primary || '').trim().toUpperCase();
    let brandOther = new Set((v.vehicle_brand_other || '').split('/').map((b) => b.trim().toUpperCase()).filter(Boolean));
    const brandOptions = (catValue, keep) => {
      const list = (byType[(catValue || '').charAt(0)] || byType[''] || m.vehicle_brands || []).slice();
      // Märken som redan står på artikeln finns kvar även om de inte hör till typen.
      const extra = (keep || []).filter((b) => b && !list.includes(b));
      if (extra.length) { const pos = list.indexOf('UNIVERSAL'); list.splice(pos < 0 ? list.length : pos, 0, ...extra); }
      return list;
    };

    const bg = openModal(`
      ${topbar(isNew ? t('editor.new') : t('editor.edit'), { actions: `<button class="icon-btn" id="ed-close" aria-label="${esc(t('cancel'))}">✕</button>` })}
      <div class="content">
        <div class="section-title">${esc(t('editor.section.basic'))}</div>
        <div class="card">
          <div class="field"><label>${esc(t('field.productName'))}</label><input id="e-name" value="${esc(v.product_name || '')}" required></div>
          <div class="field"><label>${esc(t('field.supplier'))}</label><select id="e-supplier"><option value="">${esc(t('none'))}</option>${suppliers.map((s) => `<option value="${esc(s.code)}" ${supplierCode === s.code ? 'selected' : ''}>${esc(s.code + ' - ' + s.name)}</option>`).join('')}</select></div>
          <div class="field"><label>${esc(t('field.productBrand'))}</label><input id="e-pbrand" list="e-pbrands" value="${esc(v.product_brand || '')}" autocorrect="off"><datalist id="e-pbrands">${(m.product_brands || []).map((b) => `<option value="${esc(b)}">`).join('')}</datalist></div>
          <div class="field"><label>${esc(t('field.shelf'))}</label><input id="e-shelf" class="mono" value="${esc(v.shelf_location || '')}" autocapitalize="characters"></div>
        </div>
        <div class="section-title">${esc(t('editor.section.categories'))}</div>
        <div class="card">
          <div class="field"><label>${esc(t('field.mainCategory'))}</label>
            <select id="e-cat"><option value="">${esc(t('none'))}</option>${catOptions(catKey)}</select></div>
          <div class="field"><label>${esc(t('field.subCategory'))}</label><select id="e-sub"></select></div>
          <div class="field"><label>${esc(t('field.brandPrimary'))}</label><select id="e-bprimary"></select></div>
          <div class="field"><label>${esc(t('field.brandOther'))}</label><div class="chips" id="e-brands"></div></div>
        </div>
        <div class="section-title">${esc(t('editor.section.identifiers'))}</div>
        <div class="card">
          <div class="field"><label>${esc(t('field.barcode'))}</label><div class="inline"><input id="e-barcode" class="mono" value="${esc(v.barcode || '')}" autocapitalize="characters" autocorrect="off"><button type="button" class="icon-btn" id="e-scan">${ICONS.camera}</button></div></div>
          <div class="field"><label>${esc(t('field.orgArticleNo'))}</label><input id="e-org" class="mono" value="${esc(v.org_article_no || '')}" autocorrect="off" autocapitalize="none"></div>
          <div class="field"><label>${esc(t('field.oemPrimary'))}</label><input id="e-oem" class="mono" value="${esc(v.oem_primary || '')}" autocorrect="off" autocapitalize="none"></div>
          <div class="field"><label>${esc(t('field.oemOther'))}</label><input id="e-oem2" class="mono" value="${esc(v.oem_other || '')}" autocorrect="off" autocapitalize="none"></div>
        </div>
        <div class="section-title">${esc(t('editor.section.stock'))}</div>
        <div class="card">
          <div class="field"><label>${esc(t('field.quantity'))}</label><input id="e-qty" type="number" inputmode="numeric" value="${v.quantity ?? 0}"></div>
          <div class="field"><label>${esc(t('field.unitCost'))}</label><input id="e-cost" inputmode="decimal" value="${v.unit_cost != null ? v.unit_cost.toFixed(2) : ''}"></div>
          <div class="field"><label>${esc(t('field.currency'))}</label><div class="segmented" id="e-cur">${m.currencies.map((c) => `<button type="button" class="${(v.currency || 'SEK') === c ? 'active' : ''}" data-c="${c}">${c}</button>`).join('')}</div></div>
          <div class="field"><label>${esc(t('field.lastInventoried'))}</label><div class="inline"><input id="e-inv" type="date" value="${esc(v.last_inventory_check || '')}"><button type="button" class="chip" id="e-today">${esc(t('editor.today'))}</button></div></div>
        </div>
        <div class="section-title">${esc(t('editor.section.articleNumber'))}</div>
        <div class="card">
          <div class="field"><label>${esc(t('field.articleNumber'))}</label><input id="e-artno" class="mono" value="${esc(v.article_number || '')}" autocapitalize="characters" autocorrect="off"></div>
        </div>
        <div id="e-info" class="status err" hidden></div>
        <button class="btn primary big" id="e-save">${esc(t('save'))}</button>
      </div>`);

    const q = (s) => $(s, bg);
    const fillSubs = () => {
      const k = q('#e-cat').value;
      const subs = k ? m.sub_categories.filter((s) => s.k === k) : [];
      q('#e-sub').innerHTML = `<option value="">${esc(t('none'))}</option>` + subs.map((s) => `<option value="${s.uu}" ${uu === s.uu ? 'selected' : ''}>${esc(s.uu + ' - ' + s.name)}</option>`).join('');
      q('#e-sub').disabled = !subs.length;
    };
    fillSubs();
    // Ritar "Primärt för" och "Kan även passa" för vald fordonstyp.
    const fillBrands = (keep) => {
      const list = brandOptions(q('#e-cat').value, keep);
      if (!list.includes(brandPrimary)) brandPrimary = '';
      brandOther = new Set([...brandOther].filter((b) => list.includes(b)));
      q('#e-bprimary').innerHTML = `<option value="">${esc(t('none'))}</option>` + list.map((b) => `<option value="${esc(b)}" ${brandPrimary === b ? 'selected' : ''}>${esc(b)}</option>`).join('');
      q('#e-brands').innerHTML = list.map((b) => `<button type="button" class="chip ${brandOther.has(b) ? 'active' : ''}" data-b="${esc(b)}">${esc(b)}</button>`).join('');
      $$('#e-brands .chip', bg).forEach((c) => c.onclick = () => {
        const b = c.dataset.b;
        if (brandOther.has(b)) brandOther.delete(b);
        else {
          // UNIVERSAL utesluter de andra märkena, och tvärtom.
          if (b === 'UNIVERSAL') brandOther.clear(); else brandOther.delete('UNIVERSAL');
          brandOther.add(b);
        }
        fillBrands();
      });
    };
    fillBrands([brandPrimary, ...brandOther]);
    q('#e-bprimary').onchange = () => { brandPrimary = q('#e-bprimary').value; };
    q('#e-cat').onchange = () => { uu = ''; fillSubs(); fillBrands(); };
    q('#e-sub').onchange = () => { uu = q('#e-sub').value; };
    q('#ed-close').onclick = closeModal;
    $$('#e-cur button', bg).forEach((b) => b.onclick = () => { $$('#e-cur button', bg).forEach((x) => x.classList.remove('active')); b.classList.add('active'); });
    q('#e-today').onclick = () => { q('#e-inv').value = today(); };
    q('#e-scan').onclick = () => Scanner.captureOnce((code) => { q('#e-barcode').value = code.toUpperCase(); });

    const info = (msg) => { const el = q('#e-info'); el.textContent = msg || ''; el.hidden = !msg; };

    q('#e-save').onclick = async () => {
      info('');
      const costText = q('#e-cost').value.trim().replace(',', '.');
      const payload = {
        product_name: q('#e-name').value.trim(),
        editor_version: 2,
        main_category: q('#e-cat').value,
        category_uu: q('#e-cat').value ? (q('#e-sub').value || '') : '',
        supplier_code: q('#e-supplier').value,
        vehicle_brand_primary: brandPrimary,
        vehicle_brand_other: [...brandOther].join('/'),
        product_brand: q('#e-pbrand').value.trim(),
        barcode: q('#e-barcode').value.trim().toUpperCase(),
        org_article_no: q('#e-org').value.trim(),
        oem_primary: q('#e-oem').value.trim(),
        oem_other: q('#e-oem2').value.trim(),
        quantity: parseInt(q('#e-qty').value || '0', 10),
        unit_cost: costText ? Number(costText) : null,
        currency: $('#e-cur .active', bg).dataset.c,
        article_number: q('#e-artno').value.trim(),
        shelf_location: q('#e-shelf').value.trim(),
        last_inventory_check: q('#e-inv').value || null,
        expected_updated_at: item ? item.updated_at : null,
      };
      if (!payload.product_name) return info(I18N.lang === 'sv' ? 'Produktnamn måste fyllas i.' : 'Product name is required.');
      if (Number.isNaN(payload.quantity)) return info(I18N.lang === 'sv' ? 'Antal måste vara ett heltal.' : 'Quantity must be a whole number.');
      if (costText && Number.isNaN(payload.unit_cost)) return info(I18N.lang === 'sv' ? 'Inköpspris måste vara ett nummer.' : 'Unit cost must be a number.');
      q('#e-save').disabled = true;
      try {
        const saved = isNew ? await API.post('/items', payload) : await API.put(`/items/${item.id}`, payload, whQ(item));
        closeModal(); toast(t('done')); onSaved(saved);
      } catch (e) {
        info(e.status === 409 && /ändrats/.test(e.message) ? t('editor.conflict') : e.message);
        q('#e-save').disabled = false;
      }
    };
  },
};

// ---------------------------------------------------------------- scanner (camera)

const Scanner = {
  stream: null, reader: null, timer: null, video: null, active: false, lastCode: '', lastTime: 0,

  supported() { return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia); },

  async start(video, onCode) {
    this.stop();
    this.video = video; this.active = true;
    const emit = (code) => {
      code = (code || '').trim();
      if (!code) return;
      const now = Date.now();
      if (code === this.lastCode && now - this.lastTime < 2000) return;
      this.lastCode = code; this.lastTime = now;
      onCode(code);
    };
    if ('BarcodeDetector' in window) {
      this.stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment', width: { ideal: 1280 } }, audio: false });
      video.srcObject = this.stream;
      await video.play();
      const detector = new BarcodeDetector();
      const tick = async () => {
        if (!this.active) return;
        try { const codes = await detector.detect(video); if (codes.length) emit(codes[0].rawValue); } catch { /* frame not ready */ }
        this.timer = setTimeout(tick, 150);
      };
      tick();
    } else if (window.ZXing) {
      this.reader = new ZXing.BrowserMultiFormatReader();
      await this.reader.decodeFromConstraints({ video: { facingMode: 'environment' } }, video, (result) => { if (result) emit(result.getText()); });
    } else {
      throw new Error(t('scan.unsupported'));
    }
  },

  stop() {
    this.active = false;
    clearTimeout(this.timer);
    if (this.reader) { try { this.reader.reset(); } catch { /* ignore */ } this.reader = null; }
    if (this.stream) { this.stream.getTracks().forEach((tr) => tr.stop()); this.stream = null; }
    if (this.video) { this.video.srcObject = null; this.video = null; }
  },

  /** Opens a sheet, scans one code, closes. */
  captureOnce(onCode) {
    const bg = openModal(`
      ${topbar(t('field.barcode'), { actions: `<button class="icon-btn" id="sc-close">✕</button>` })}
      <div class="content">
        <div class="scanner"><video playsinline muted></video><div class="frame"></div><div class="overlay" id="sc-msg">${esc(t('scan.starting'))}</div></div>
        <div class="search"><input id="sc-manual" placeholder="${esc(t('scan.manual.placeholder'))}" autocapitalize="characters" autocorrect="off"><button class="btn primary" style="width:auto" id="sc-ok">${esc(t('ok'))}</button></div>
      </div>`);
    const finish = (code) => { Scanner.stop(); closeModal(); onCode(code); };
    $('#sc-close', bg).onclick = () => { Scanner.stop(); closeModal(); };
    $('#sc-ok', bg).onclick = () => { const v = $('#sc-manual', bg).value.trim(); if (v) finish(v); };
    $('#sc-manual', bg).onkeydown = (e) => { if (e.key === 'Enter') $('#sc-ok', bg).click(); };
    this.start($('video', bg), finish).then(() => { $('#sc-msg', bg).remove(); }).catch((e) => { $('#sc-msg', bg).textContent = e.name === 'NotAllowedError' ? t('scan.cameraDenied') : (e.message || t('scan.unsupported')); });
  },
};

// ---------------------------------------------------------------- scan screen

const ScanScreen = {
  busy: false,

  render() {
    render(`<div class="screen">
      ${topbar(t('scan.title'))}
      <div class="content">
        <div class="scanner"><video playsinline muted></video><div class="frame"></div><div class="flash" id="sc-flash"></div>
          <div class="overlay" id="sc-msg">${esc(t('scan.starting'))}</div>
          <div class="toggle"><button id="sc-toggle">${esc(t('scan.stop'))}</button></div></div>
        <div class="card">
          <div class="row"><input id="sc-manual" style="flex:1;border:0;font-size:16px;min-height:36px;outline:none" placeholder="${esc(t('scan.manual'))}" autocapitalize="characters" autocorrect="off"><button class="btn primary" style="width:auto;min-height:40px" id="sc-go">${esc(t('scan.go'))}</button></div>
        </div>
        <div class="section-title">${esc(t('scan.last'))}</div>
        <div class="card" id="sc-result">${this.resultHtml()}</div>
      </div>
      ${tabbar('scan')}
    </div>`);

    $('#sc-go').onclick = () => { const v = $('#sc-manual').value.trim(); if (v) { $('#sc-manual').value = ''; this.handle(v); } };
    $('#sc-manual').onkeydown = (e) => { if (e.key === 'Enter') $('#sc-go').click(); };
    $('#sc-toggle').onclick = () => { if (Scanner.active) { Scanner.stop(); $('#sc-toggle').textContent = t('scan.start'); $('#sc-msg').hidden = false; $('#sc-msg').textContent = t('scan.stop'); } else this.startCamera(); };
    this.startCamera();
  },

  startCamera() {
    const video = $('video'); if (!video) return;
    $('#sc-msg').hidden = false; $('#sc-msg').textContent = t('scan.starting');
    $('#sc-toggle').textContent = t('scan.stop');
    Scanner.start(video, (code) => this.handle(code))
      .then(() => { const m = $('#sc-msg'); if (m) m.hidden = true; })
      .catch((e) => { const m = $('#sc-msg'); if (m) m.textContent = e.name === 'NotAllowedError' ? t('scan.cameraDenied') : (e.message || t('scan.unsupported')); });
  },

  resultHtml() {
    const s = App.scan;
    let html = `<div class="row"><span class="label ${s.statusCls || ''}" style="font-size:15px">${esc(s.status || t('scan.ready'))}</span></div>`;
    if (s.lastItem) html += itemRowHtml(s.lastItem);
    return html;
  },

  drawResult() {
    const el = $('#sc-result'); if (!el) return;
    el.innerHTML = this.resultHtml();
  },

  flash(ok) {
    const f = $('#sc-flash'); if (!f) return;
    f.className = 'flash ' + (ok ? 'ok' : 'err');
    setTimeout(() => { f.className = 'flash'; }, 250);
  },

  async handle(code) {
    if (this.busy) return;
    this.busy = true;
    const s = App.scan;
    try {
      const r = await API.post('/scan', { barcode: code, mode: 'lookup', qty: 1 });
      s.lastItem = r.item; s.status = r.message; s.statusCls = 'ok';
      haptic(true); this.flash(true);
    } catch (e) {
      s.lastItem = null; s.status = e.message; s.statusCls = 'err';
      haptic(false); this.flash(false);
    }
    this.busy = false;
    this.drawResult();
  },
};


// ---------------------------------------------------------------- count (inventeringsläge)

/* Inventeringsläget: en lista över vad som är kvar att räkna. Varje avbockning
   sparas direkt i databasen (saldo + "Senast inventerad"), så listan går att
   plocka upp igen på vilken telefon som helst. "Kvar" = artiklar vars
   Senast inventerad ligger före startdatumet. Startdatum och urval sparas
   lokalt per lager. */
const CountScreen = {
  items: null,        // alla artiklar i urvalet, från /items
  search: '',
  showDone: false,
  busy: false,
  // Hur listan grupperas: 'shelf' (hylla för hylla, de utan hylla sist),
  // 'category' (som Lager-fliken) eller 'none' (en platt lista).
  group: localStorage.getItem('momentus.count.group') || 'shelf',

  // Den pågående inventeringen ligger på servern och är gemensam: den som
  // öppnar Inventera ser den och fortsätter där den förra slutade, från vilken
  // telefon och vilket konto som helst.
  sess: null,
  session() { return this.sess; },

  /** Hämtar den pågående inventeringen (eller null) från servern. */
  async sync() {
    let s = (await API.get('/count-session')).session;
    if (!s) {
      // Påbörjad i en äldre version av appen, då den bara låg i telefonen:
      // lyft upp den till servern så att den blir gemensam.
      let old = null;
      try { old = JSON.parse(localStorage.getItem('momentus.count.all') || 'null'); } catch { /* trasig - hoppa över */ }
      if (old && old.startDate) {
        s = (await API.post('/count-session', { start_date: old.startDate, shelf: old.shelf || '', main_category: old.main_category || '', resumed: true })).session;
      }
    }
    ['all', 'lager', 'legacy'].forEach((k) => localStorage.removeItem('momentus.count.' + k));
    this.sess = s ? { id: s.id, startDate: s.start_date, shelf: s.shelf, main_category: s.main_category, startedBy: s.started_by, diffs: s.diffs || [] } : null;
    return this.sess;
  },

  /** Hämtar det som räknats på andra telefoner. Körs var femte sekund medan
      Inventera visas, och när appen tas fram igen. Svaret är litet: bara de
      artiklar som ändrats sedan förra gången, inte hela listan. */
  since: null,
  polling: false,
  async refresh() {
    if (location.hash !== '#/count' || document.hidden || this.busy || this.polling || $('.modal-bg') || !API.token) return;
    this.polling = true;
    try {
      const r = await API.get('/count-session/changes', { since: this.since });
      if (location.hash !== '#/count' || $('.modal-bg')) return;
      if (r.session_id !== (this.sess ? this.sess.id : null)) { this.items = null; this.render(); return; }   // startad eller avslutad på en annan telefon
      this.since = r.now;
      if (!this.sess || !this.items || this.busy) return;
      let changed = false;
      for (const c of r.items) {
        const item = this.items.find((i) => i.id === c.id && i.warehouse === c.warehouse);
        if (!item) continue;
        if (item.quantity !== c.quantity || item.last_inventory_check !== c.last_inventory_check || (item.shelf_location || '') !== (c.shelf_location || '')) {
          Object.assign(item, { quantity: c.quantity, last_inventory_check: c.last_inventory_check, shelf_location: c.shelf_location });
          changed = true;
        }
      }
      if (changed) this.renderList();
    } catch { /* tappad uppkoppling - nästa försök om några sekunder */ } finally { this.polling = false; }
  },

  isDone(item, sess) { return !!item.last_inventory_check && item.last_inventory_check >= sess.startDate; },
  remaining(sess) { return (this.items || []).filter((i) => !this.isDone(i, sess)); },
  done(sess) { return (this.items || []).filter((i) => this.isDone(i, sess)); },

  async render() {
    // Visa något direkt, och hämta sedan inventeringen som pågår.
    if (!$('#ct-list') && !$('#ct-start')) {
      render(`<div class="screen">${topbar(t('count.title'))}<div class="content"><div class="empty">${esc(t('loading'))}</div></div>${tabbar('count')}</div>`);
    }
    try { await this.sync(); } catch (e) {
      if (location.hash === '#/count') { render(`<div class="screen">${topbar(t('count.title'))}<div class="content"><div class="empty">${esc(e.message)}</div></div>${tabbar('count')}</div>`); }
      return;
    }
    if (location.hash !== '#/count') return;    // hann byta flik under tiden
    this.draw();
  },

  draw() {
    const sess = this.session();
    if (!sess) { this.renderStart(); return; }
    render(`<div class="screen">
      ${topbar(t('count.title'), { actions: `
        <button class="icon-btn" id="ct-scan" aria-label="${esc(t('field.barcode'))}">${ICONS.camera}</button>
        <button class="icon-btn" id="ct-menu">${ICONS.menu}</button>` })}
      <div class="content">
        <div class="card"><div class="count-progress" id="ct-progress"></div></div>
        <div class="search"><input id="ct-search" type="search" placeholder="${esc(t('count.searchPrompt'))}" value="${esc(this.search)}" autocapitalize="none" autocorrect="off"></div>
        <div class="segmented" id="ct-group">${[['shelf', 'count.group.shelf'], ['category', 'count.group.category'], ['none', 'count.group.none']].map(([v, k]) =>
          `<button type="button" data-g="${v}" class="${this.group === v ? 'active' : ''}">${esc(t(k))}</button>`).join('')}</div>
        <div id="ct-list"><div class="empty">${esc(t('loading'))}</div></div>
      </div>
      ${tabbar('count')}
    </div>`);
    $('#ct-search').oninput = (e) => { this.search = e.target.value; this.renderList(); };
    $$('#ct-group button').forEach((b) => b.onclick = () => {
      this.group = b.dataset.g; localStorage.setItem('momentus.count.group', this.group);
      $$('#ct-group button').forEach((x) => x.classList.toggle('active', x === b));
      this.renderList();
    });
    $('#ct-scan').onclick = () => Scanner.captureOnce((code) => this.scanned(code));
    $('#ct-menu').onclick = () => this.menu();
    this.load();
  },

  renderStart() {
    const m = App.meta || { main_categories: {} };
    const cats = Object.keys(m.main_categories);
    const shelves = Array.from(new Set((App.itemsCache || []).map((i) => (i.shelf_location || '').trim()).filter(Boolean))).sort();
    render(`<div class="screen">
      ${topbar(t('count.title'))}
      <div class="content">
        <div class="card"><div class="row" style="flex-direction:column;align-items:flex-start;gap:6px">
          <b>${esc(t('count.title'))}</b><div class="muted small">${esc(t('count.intro'))}</div></div></div>
        <div class="section-title">${esc(t('count.scope'))}</div>
        <div class="card">
          <div class="field"><label>${esc(t('inventory.filter.shelf'))}</label>
            <select id="ct-shelf"><option value="">${esc(t('count.scope.all'))}</option>${shelves.map((s) => `<option>${esc(s)}</option>`).join('')}</select></div>
          <div class="field"><label>${esc(t('inventory.filter.category'))}</label>
            <select id="ct-cat"><option value="">${esc(t('all'))}</option>${catOptions('')}</select></div>
        </div>
        <button class="btn primary big" id="ct-start">${ICONS.check}${esc(t('count.start'))}</button>
      </div>
      ${tabbar('count')}
    </div>`);
    // Hyllistan bygger på senast laddade lagerlista - hämta den om den saknas.
    if (!App.itemsCache) API.get('/items').then((r) => { App.itemsCache = r.items; if (location.hash === '#/count' && !this.session()) this.renderStart(); }).catch(() => {});
    $('#ct-start').onclick = async () => {
      const btn = $('#ct-start'); btn.disabled = true;
      try {
        // Har någon annan hunnit starta en inventering får man den i stället.
        await API.post('/count-session', { start_date: today(), shelf: $('#ct-shelf').value, main_category: $('#ct-cat').value });
      } catch (e) { btn.disabled = false; toast(e.message, true); return; }
      this.search = ''; this.showDone = false; this.items = null;
      this.render();
    };
  },

  async load() {
    const sess = this.session(); if (!sess || !$('#ct-list')) return;
    try {
      // Tidpunkten som de täta uppdateringarna räknar från (se refresh).
      this.since = (await API.get('/count-session/changes')).now;
      const r = await API.get('/items', { main_category: sess.main_category, shelf_location: sess.shelf, sort: 'shelf_location' });
      this.items = r.items;
      this.renderList();
    } catch (e) { toast(e.message, true); }
  },

  rowHtml(item, done) {
    const shelf = (item.shelf_location || '').trim();
    return `<div class="count-row ${done ? 'done' : ''}" data-key="${itemKey(item)}">
      <button class="count-main" data-act="count">
        <div class="name">${esc(item.product_name)}</div>
        <div class="meta">
          ${item.org_article_no ? `<span class="artno">${esc(item.org_article_no)}</span>` : ''}
          ${shelf ? `<span class="shelf-tag">${esc(shelf)}</span>` : ''}
        </div>
      </button>
      <div class="count-qty">${item.quantity}</div>
      <button class="count-tick" data-act="${done ? 'count' : 'tick'}" aria-label="${esc(done ? t('count.recount') : t('count.tick'))}">${done ? ICONS.refresh : ICONS.check}</button>
    </div>`;
  },

  renderList() {
    const el = $('#ct-list'); const sess = this.session();
    if (!el || !sess || !this.items) return;
    const total = this.items.length;
    const doneList = this.done(sess);
    let rem = this.remaining(sess);
    const q = this.search.trim().toLowerCase();
    if (q) rem = rem.filter((i) => [i.product_name, i.article_number, i.barcode, i.shelf_location, i.org_article_no, i.oem].some((v) => (v || '').toLowerCase().includes(q)));

    const pct = total ? Math.round(doneList.length / total * 100) : 0;
    $('#ct-progress').innerHTML = `
      <div class="count-progress-text"><b>${esc(t('count.remaining', total - doneList.length, total))}</b><span class="muted small">${esc(sess.startedBy ? t('count.startedBy', sess.startDate, sess.startedBy) : t('count.started', sess.startDate))}${sess.shelf ? ' · ' + esc(sess.shelf) : ''}</span></div>
      <div class="bar"><div style="width:${pct}%"></div></div>`;

    let html = '';
    if (!total) html += `<div class="empty">${esc(t('count.nothing'))}</div>`;
    else if (!rem.length && !q) html += `<div class="empty count-alldone">${esc(t('count.allDone'))}</div>`;
    else if (!rem.length) html += `<div class="empty">${esc(t('inventory.empty'))}</div>`;
    else {
      const byName = (a, b) => (a.product_name || '').localeCompare(b.product_name || '', 'sv');
      const groupHtml = (label, list) => `<div class="group-head">${esc(label)} <span class="sub">${list.length}</span></div><div class="card">${list.map((i) => this.rowHtml(i, false)).join('')}</div>`;
      if (this.group === 'shelf') {
        // Hylla för hylla i hyllordning (A2 före A10); de utan hyllplats i en egen grupp sist.
        const byShelf = new Map(); const noShelf = [];
        for (const it of rem) { const k = (it.shelf_location || '').trim(); if (!k) noShelf.push(it); else { if (!byShelf.has(k)) byShelf.set(k, []); byShelf.get(k).push(it); } }
        for (const shelf of Array.from(byShelf.keys()).sort(naturalCompare)) html += groupHtml(shelf, byShelf.get(shelf).sort(byName));
        if (noShelf.length) html += groupHtml(t('count.group.noShelf'), noShelf.sort(byName));
      } else if (this.group === 'category') {
        const byCat = new Map();
        for (const it of rem) { const k = it.main_label + ' · ' + it.sub_label; if (!byCat.has(k)) byCat.set(k, []); byCat.get(k).push(it); }
        for (const k of Array.from(byCat.keys()).sort(naturalCompare)) html += groupHtml(k, byCat.get(k).sort(byName));
      } else {
        html += `<div class="card">${rem.slice().sort(byName).map((i) => this.rowHtml(i, false)).join('')}</div>`;
      }
    }
    if (doneList.length) {
      html += `<button class="btn ghost" id="ct-toggle-done">${esc(this.showDone ? t('count.hideDone', doneList.length) : t('count.showDone', doneList.length))}</button>`;
      if (this.showDone) html += `<div class="card">${doneList.slice().reverse().map((i) => this.rowHtml(i, true)).join('')}</div>`;
    }
    if (!rem.length && !q && total) html += `<button class="btn primary big" id="ct-finish">${esc(t('count.finish'))}</button>`;
    el.innerHTML = html;

    $$('.count-row', el).forEach((row) => {
      const item = this.items.find((i) => itemKey(i) === row.dataset.key);
      $$('[data-act]', row).forEach((b) => b.onclick = () => (b.dataset.act === 'tick' ? this.tick(item, row) : this.openSheet(item)));
    });
    const tog = $('#ct-toggle-done', el); if (tog) tog.onclick = () => { this.showDone = !this.showDone; this.renderList(); };
    const fin = $('#ct-finish', el); if (fin) fin.onclick = () => this.finish();
  },

  /** Bocka av: räknat antal = saldot i systemet. */
  async tick(item, row) {
    if (this.busy) return;
    this.busy = true;
    row.classList.add('ticked');
    try {
      await this.submit(item, item.quantity);
      haptic(true);
      setTimeout(() => this.renderList(), 180);
    } catch (e) { row.classList.remove('ticked'); haptic(false); toast(e.message, true); }
    this.busy = false;
  },

  async submit(item, counted, shelf) {
    const body = { counted, day: today() };
    if (shelf !== undefined) body.shelf_location = shelf;
    const r = await API.post(`/items/${item.id}/count`, body, whQ(item));
    Object.assign(item, r.item);
    if (r.delta !== 0) toast(t('count.diff', r.qty_before, counted, (r.delta > 0 ? '+' : '') + r.delta));
    return r;
  },

  /** Alla hyllplatser som finns i urvalet, för förslagslistan i antalsrutan. */
  shelves() {
    return Array.from(new Set((this.items || []).map((i) => (i.shelf_location || '').trim()).filter(Boolean))).sort(naturalCompare);
  },

  /** Ange räknat antal för hand (och hyllplats, om artikeln saknar en eller ska flyttas). */
  openSheet(item) {
    let n = item.quantity;
    const curShelf = (item.shelf_location || '').trim();
    const bg = openModal(`
      ${topbar(t('count.sheet.title'), { actions: `<button class="icon-btn" id="cs-close">✕</button>` })}
      <div class="content">
        <div class="card">
          <div class="row" style="flex-direction:column;align-items:flex-start;gap:4px"><b>${esc(item.product_name)}</b>
            <div class="small muted">${esc(item.org_article_no || '')} ${item.shelf_location ? `<span class="shelf-tag">${esc(item.shelf_location)}</span>` : ''}</div></div>
          <div class="row"><span class="label muted">${esc(t('count.sheet.system'))}</span><span class="value" style="font-weight:700;font-size:18px">${item.quantity}</span></div>
          <div class="count-input">
            <button id="cs-minus">−</button>
            <input id="cs-val" type="number" inputmode="numeric" min="0" value="${n}">
            <button id="cs-plus">+</button>
          </div>
          <div class="field"><label>${esc(curShelf ? t('field.shelf') : t('count.sheet.noShelf'))}</label>
            <input id="cs-shelf" class="mono" list="cs-shelves" value="${esc(curShelf)}" placeholder="${esc(t('count.sheet.shelfPlaceholder'))}" autocapitalize="characters" autocorrect="off">
            <datalist id="cs-shelves">${this.shelves().map((sh) => `<option value="${esc(sh)}">`).join('')}</datalist></div>
        </div>
        <button class="btn primary big" id="cs-save">${esc(t('count.sheet.save'))}</button>
        <button class="btn" id="cs-match">${ICONS.check}${esc(t('count.sheet.match', item.quantity))}</button>
      </div>`);
    const inp = $('#cs-val', bg);
    const set = (v) => { n = Math.max(0, Math.min(999999, Number.isNaN(v) ? 0 : v)); inp.value = n; };
    $('#cs-minus', bg).onclick = () => set(n - 1);
    $('#cs-plus', bg).onclick = () => set(n + 1);
    inp.oninput = () => set(parseInt(inp.value, 10));
    inp.onfocus = () => inp.select();
    $('#cs-close', bg).onclick = closeModal;
    const save = async (val) => {
      $('#cs-save', bg).disabled = true;
      const shelf = $('#cs-shelf', bg).value.trim().toUpperCase();
      try { await this.submit(item, val, shelf !== curShelf ? shelf : undefined); haptic(true); closeModal(); this.renderList(); }
      catch (e) { haptic(false); toast(e.message, true); $('#cs-save', bg).disabled = false; }
    };
    $('#cs-save', bg).onclick = () => save(n);
    $('#cs-match', bg).onclick = () => save(item.quantity);
    setTimeout(() => inp.focus(), 50);
  },

  async scanned(code) {
    const sess = this.session(); if (!sess) return;
    const c = code.trim().toUpperCase();
    // Samma streckkod kan finnas i båda lagren: ta först den som inte är räknad än.
    const same = (this.items || []).filter((i) => (i.barcode || '').trim().toUpperCase() === c);
    let item = same.find((i) => !this.isDone(i, sess)) || same[0];
    if (!item) {
      try { await API.get('/items/by-barcode/' + encodeURIComponent(c)); toast(t('count.scanNotInList'), true); }
      catch { toast(t('count.barcodeMissing'), true); }
      haptic(false); return;
    }
    haptic(true);
    this.openSheet(item);
  },

  menu() {
    const bg = openModal(`<div class="sheet-actions">
      <button class="btn" id="cm-finish">${esc(t('count.finish'))}</button>
      <button class="btn danger" id="cm-abort">${esc(t('count.abort'))}</button>
      <button class="btn ghost" id="cm-cancel">${esc(t('cancel'))}</button></div>`);
    $('#cm-cancel', bg).onclick = closeModal;
    $('#cm-finish', bg).onclick = () => { closeModal(); this.finish(); };
    $('#cm-abort', bg).onclick = async () => {
      closeModal();
      if (!await confirmDialog(t('count.abort'), t('count.abort.confirm'), t('count.abort'))) return;
      await this.end('aborted');
    };
  },

  /** Stänger den gemensamma inventeringen (för alla telefoner). */
  async end(how) {
    const sess = this.session();
    try { if (sess) await API.post(`/count-session/${sess.id}/end`, { how }); } catch (e) { toast(e.message, true); return; }
    this.sess = null; this.items = null; this.render();
  },

  async finish() {
    // Hämta det senaste först: avvikelserna räknas ut på servern och tar med
    // det som räknats på andra telefoner.
    try { await this.sync(); } catch (e) { toast(e.message, true); return; }
    const sess = this.session(); if (!sess) { this.items = null; this.draw(); return; }
    const rem = this.remaining(sess);
    if (rem.length && !await confirmDialog(t('count.finish.confirm'), t('count.finish.message', rem.length), t('count.finish'), false)) return;
    const diffs = sess.diffs || [];
    const bg = openModal(`
      ${topbar(t('count.summary.title'), { actions: `<button class="icon-btn" id="cf-close">✕</button>` })}
      <div class="content">
        <div class="card"><div class="row"><b>${esc(t('count.summary.counted', this.done(sess).length))}</b></div>
          <div class="row muted small">${esc(sess.startedBy ? t('count.startedBy', sess.startDate, sess.startedBy) : t('count.started', sess.startDate))}${sess.shelf ? ' · ' + esc(sess.shelf) : ''}</div></div>
        <div class="section-title">${esc(t('count.summary.diffs'))}</div>
        <div class="card">${diffs.length ? diffs.map((d) => `<div class="row"><span class="label">${esc(d.name)}</span>
          <span class="value" style="font-variant-numeric:tabular-nums">${d.before} → ${d.after} <b class="${d.after > d.before ? 'in-ink' : 'out-ink'}">(${d.after > d.before ? '+' : ''}${d.after - d.before})</b></span></div>`).join('')
        : `<div class="row muted">${esc(t('count.summary.noDiffs'))}</div>`}</div>
        ${rem.length ? `<div class="section-title">${esc(t('count.summary.remaining'))}</div><div class="card">${rem.map((i) => `<div class="row"><span class="label">${esc(i.product_name)}</span><span class="value small">${esc(i.shelf_location || '')}</span></div>`).join('')}</div>` : ''}
        <button class="btn primary big" id="cf-ok">${esc(t('count.finish'))}</button>
      </div>`);
    // "Klar" avslutar inventeringen för alla. Krysset stänger bara
    // sammanfattningen - inventeringen ligger kvar och kan fortsättas.
    $('#cf-ok', bg).onclick = () => { closeModal(); this.end('finished'); };
    $('#cf-close', bg).onclick = closeModal;
  },
};

// Håll inventeringslistan aktuell när flera räknar samtidigt.
setInterval(() => CountScreen.refresh(), 5000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) CountScreen.refresh(); });

// ---------------------------------------------------------------- more

const MoreScreen = {
  render() {
    render(`<div class="screen">
      ${topbar(t('more.title'))}
      <div class="content">
        <div class="card">
          <button class="row-btn" data-nav="#/more/transactions"><span class="label">${esc(t('more.transactions'))}</span><span class="chev">${ICONS.chev}</span></button>
          <button class="row-btn" data-nav="#/more/duplicates"><span class="label">${esc(t('more.duplicates'))}</span><span class="chev">${ICONS.chev}</span></button>
          <button class="row-btn" data-nav="#/more/export"><span class="label">${esc(t('more.export'))}</span><span class="chev">${ICONS.chev}</span></button>
        </div>
        <div class="section-title">${esc(t('more.settings'))}</div>
        <div class="card"><div class="row"><span class="label">${esc(t('language'))}</span>
          <div class="segmented" style="width:200px"><button data-lang="sv" class="${I18N.lang === 'sv' ? 'active' : ''}">Svenska</button><button data-lang="en" class="${I18N.lang === 'en' ? 'active' : ''}">English</button></div></div></div>
        <div class="section-title">${esc(t('more.account'))}</div>
        <div class="card">
          <div class="row"><span class="label muted">${esc(t('login.username'))}</span><span class="value">${esc(App.user.display_name || App.user.username)}</span></div>
          <div class="row"><span class="label muted">${esc(t('more.server'))}</span><span class="value small">${esc(location.host)}</span></div>
          <button class="row-btn" id="mo-logout" style="color:var(--danger)"><span class="label">${esc(t('logout'))}</span></button>
        </div>
        <div class="muted small" style="text-align:center;padding:8px">${esc(t('more.about'))} · v${APP_VERSION}</div>
        ${installHint()}
      </div>
      ${tabbar('more')}
    </div>`);
    $$('[data-lang]').forEach((b) => b.onclick = () => { I18N.set(b.dataset.lang); this.render(); });
    $('#mo-logout').onclick = async () => { if (await confirmDialog(t('logout.confirm'), '', t('logout'))) App.logout(); };
  },
};

const TransactionsScreen = {
  async render() {
    render(`<div class="screen">${topbar(t('tx.title'), { back: '#/more' })}<div class="content"><div class="card" id="tx-list"><div class="row muted">${esc(t('loading'))}</div></div></div>${tabbar('more')}</div>`);
    try {
      const txs = await API.get('/transactions', { limit: 300 });
      $('#tx-list').innerHTML = txs.length ? txs.map((tx) => txRowHtml(tx, true)).join('') : `<div class="row muted">${esc(t('item.transactions.empty'))}</div>`;
    } catch (e) { toast(e.message, true); }
  },
};

const DuplicatesScreen = {
  async render() {
    render(`<div class="screen">${topbar(t('dup.title'), { back: '#/more' })}<div class="content" id="dup"><div class="empty">${esc(t('loading'))}</div></div>${tabbar('more')}</div>`);
    try {
      const d = await API.get('/duplicates');
      const group = (title, list) => list.length ? `<div class="section-title">${esc(title)}</div><div class="card">${list.map((g) => `
        <div class="row" style="flex-direction:column;align-items:stretch;gap:6px">
          <div style="display:flex;justify-content:space-between"><span style="font-family:var(--mono)">${esc(g.value)}</span><span class="small muted">${esc(g.warehouse_name || '')} · ${esc(t('dup.count', g.count))}</span></div>
          <div class="chips">${g.ids.map((id) => `<button class="chip" data-nav="${itemNav(g.warehouse, id)}">#${id}</button>`).join('')}</div>
        </div>`).join('')}</div>` : '';
      const html = group(t('dup.orgArticleNo'), d.org_article_no) + group(t('dup.articleNumber'), d.article_number) + group(t('dup.barcode'), d.barcode);
      $('#dup').innerHTML = html || `<div class="empty">${esc(t('dup.none'))}</div>`;
    } catch (e) { toast(e.message, true); }
  },
};

const ExportScreen = {
  render() {
    const m = App.meta || { main_categories: {}, vehicle_brands: [], column_definitions: [] };
    const f = App.filters;
    const cols = m.column_definitions.map((c) => c[0]);
    const colLabel = { shelf_location: 'field.shelf', subcategory: 'field.subCategory', article_number: 'field.articleNumber', vehicle_brand: 'field.vehicleBrand', product_brand: 'field.productBrand', supplier_name: 'field.supplier', warehouse_name: 'field.warehouse', org_article_no: 'field.orgArticleNo', oem: 'field.oem', barcode: 'field.barcode', quantity: 'field.quantity', unit_cost: 'field.unitCost', currency: 'field.currency', last_inventory_check: 'field.lastInventoried' };
    const cats = Object.keys(m.main_categories);
    render(`<div class="screen">
      ${topbar(t('export.title'), { back: '#/more' })}
      <div class="content">
        <div class="card">
          <div class="field"><label>${esc(t('export.format'))}</label><div class="segmented" id="x-fmt">${[['xlsx', 'Excel'], ['csv', 'CSV'], ['pdf', 'PDF'], ['docx', 'Word']].map(([v, l], i) => `<button class="${i === 0 ? 'active' : ''}" data-f="${v}">${l}</button>`).join('')}</div></div>
          <div class="field"><label>${esc(t('export.docTitle'))}</label><input id="x-title" placeholder="${esc(t('export.defaultTitle'))}"></div>
        </div>
        <div class="section-title">${esc(t('export.scope'))}</div>
        <div class="card">
          <div class="field"><label>${esc(t('search'))}</label><input id="x-search" value="${esc(f.search)}"></div>
          <div class="field"><label>${esc(t('inventory.filter.category'))}</label><select id="x-cat"><option value="">${esc(t('all'))}</option>${catOptions(f.main_category)}</select></div>
          <div class="field"><label>${esc(t('inventory.filter.brand'))}</label><select id="x-brand"><option value="">${esc(t('all'))}</option>${m.vehicle_brands.map((b) => `<option ${f.vehicle_brand === b ? 'selected' : ''}>${esc(b)}</option>`).join('')}</select></div>
        </div>
        <div class="section-title">${esc(t('export.columns'))}</div>
        <div class="card">${cols.map((c) => `<label class="field check"><span>${esc(t(colLabel[c] || c))}</span><input type="checkbox" class="x-col" value="${c}" checked></label>`).join('')}</div>
        <div class="section-title">${esc(t('export.options'))}</div>
        <div class="card">
          <label class="field check"><span>${esc(t('export.grouped'))}</span><input type="checkbox" id="x-grouped" checked></label>
          <label class="field check"><span>${esc(t('export.landscape'))}</span><input type="checkbox" id="x-land" checked></label>
          <label class="field check"><span>${esc(t('export.pageBreak'))}</span><input type="checkbox" id="x-break"></label>
          <label class="field check"><span>${esc(t('export.summary'))}</span><input type="checkbox" id="x-sum" checked></label>
        </div>
        <button class="btn primary big" id="x-go">${esc(t('export.create'))}</button>
        <div class="muted small" id="x-msg" style="text-align:center"></div>
      </div>
      ${tabbar('more')}
    </div>`);
    $$('#x-fmt button').forEach((b) => b.onclick = () => $$('#x-fmt button').forEach((x) => x.classList.toggle('active', x === b)));
    $('#x-go').onclick = () => this.create();
  },

  async create() {
    const btn = $('#x-go'); btn.disabled = true; $('#x-msg').textContent = t('export.downloading');
    const req = {
      format: $('#x-fmt .active').dataset.f,
      title: $('#x-title').value.trim() || t('export.defaultTitle'),
      columns: $$('.x-col:checked').map((c) => c.value),
      search: $('#x-search').value.trim() || null,
      main_category: $('#x-cat').value || null,
      vehicle_brand: $('#x-brand').value || null,
      in_stock: !!App.filters.in_stock,
      grouped: $('#x-grouped').checked, landscape: $('#x-land').checked,
      page_break_per_main: $('#x-break').checked, include_summary: $('#x-sum').checked,
    };
    try {
      const res = await API.req('POST', '/export', { body: req, raw: true });
      const blob = await res.blob();
      const name = (res.headers.get('Content-Disposition') || '').match(/filename="([^"]+)"/)?.[1] || `momentus.${req.format}`;
      const file = new File([blob], name, { type: blob.type });
      if (navigator.canShare && navigator.canShare({ files: [file] })) {
        await navigator.share({ files: [file], title: req.title });
        $('#x-msg').textContent = t('export.ready');
      } else {
        const url = URL.createObjectURL(blob);
        const a = Object.assign(document.createElement('a'), { href: url, download: name });
        document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 10000);
        $('#x-msg').textContent = t('export.done');
      }
    } catch (e) {
      if (e.name !== 'AbortError') $('#x-msg').textContent = e.message || String(e);
    }
    btn.disabled = false;
  },
};

// ---------------------------------------------------------------- boot

App.init();
