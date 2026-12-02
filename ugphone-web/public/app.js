(() => {
  'use strict';

  const $ = (s) => document.querySelector(s);
  const LS_KEY = 'ugphone.cookies.v1';
  const grid = $('#grid');
  const empty = $('#empty');
  const statusEl = $('#status');
  const cookieList = $('#cookieList');

  let cookies = loadCookies();
  let editingId = null;
  const sessions = new Map(); // key -> { devices, session, cookieName, error }
  const frames = new Map();   // service_id -> iframe element
  let autoTimer = null;

  function loadCookies() {
    try {
      const raw = JSON.parse(localStorage.getItem(LS_KEY) || '[]');
      return Array.isArray(raw) ? raw : [];
    } catch { return []; }
  }
  function saveCookies() { localStorage.setItem(LS_KEY, JSON.stringify(cookies)); }
  function uid() { return 'd_' + Math.random().toString(36).slice(2, 10); }
  function esc(s) { return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
  function status(text) { statusEl.textContent = text; }

  function parseCookieInput(text) {
    const t = text.trim();
    if (!t) throw new Error('Chưa nhập cookie');
    if (t.startsWith('{')) {
      const obj = JSON.parse(t);
      if (!obj || typeof obj !== 'object') throw new Error('Cookie JSON không hợp lệ');
      return obj;
    }
    const obj = {};
    for (const part of t.split(';')) {
      const i = part.indexOf('=');
      if (i < 0) continue;
      const k = part.slice(0, i).trim();
      let v = part.slice(i + 1).trim();
      try { v = decodeURIComponent(v); } catch {}
      obj[k] = v;
    }
    if (!obj['UGPHONE-Token'] && !obj['access-token']) throw new Error('Thiếu UGPHONE-Token');
    return obj;
  }

  /* ---------------- cookie sidebar ---------------- */
  function renderCookieList() {
    $('#cookieCount').textContent = cookies.length;
    cookieList.innerHTML = cookies.map(c => {
      const obj = (() => { try { return typeof c.value === 'string' ? JSON.parse(c.value) : c.value; } catch { return {}; } })();
      const token = obj['UGPHONE-Token'] || obj['access-token'] || '';
      return `<div class="cookie-item ${c.active ? 'active' : ''}" data-id="${c.id}">
        <div class="row">
          <span class="name">${esc(c.name)}</span>
          <span>
            <button class="icon-btn" data-edit="${c.id}" title="Sửa">✎</button>
            <button class="icon-btn" data-del="${c.id}" title="Xóa">🗑</button>
          </span>
        </div>
        <div class="meta">${esc(token ? token.slice(0, 10) + '…' : 'cookie')} · ${esc(c.deviceCount ?? '?')} máy</div>
      </div>`;
    }).join('');
    cookieList.querySelectorAll('.cookie-item').forEach(el => {
      el.addEventListener('click', (e) => {
        if (e.target.closest('[data-edit]') || e.target.closest('[data-del]')) return;
        const c = cookies.find(x => x.id === el.dataset.id);
        if (!c) return;
        cookies.forEach(x => { x.active = x.id === c.id; });
        saveCookies(); renderCookieList(); renderGrid();
      });
    });
    cookieList.querySelectorAll('[data-edit]').forEach(b => b.addEventListener('click', (e) => {
      e.stopPropagation(); openModal(cookies.find(x => x.id === b.dataset.edit));
    }));
    cookieList.querySelectorAll('[data-del]').forEach(b => b.addEventListener('click', (e) => {
      e.stopPropagation();
      cookies = cookies.filter(x => x.id !== b.dataset.del);
      saveCookies(); renderCookieList(); renderGrid();
    }));
  }

  function openModal(cookie) {
    editingId = cookie?.id || null;
    $('#modalTitle').textContent = cookie ? 'Sửa cookie' : 'Thêm cookie';
    $('#cookieName').value = cookie?.name || '';
    $('#cookieValue').value = typeof cookie?.value === 'string' ? cookie.value : JSON.stringify(cookie?.value || {}, null, 2);
    $('#cookieError').textContent = '';
    $('#cookieModal').classList.remove('hidden');
    setTimeout(() => $('#cookieName').focus(), 50);
  }
  $('#addCookieBtn').addEventListener('click', () => openModal(null));
  document.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', () => $('#cookieModal').classList.add('hidden')));

  $('#saveCookieBtn').addEventListener('click', () => {
    try {
      const name = $('#cookieName').value.trim();
      const value = parseCookieInput($('#cookieValue').value);
      if (!name) throw new Error('Chưa nhập tên thiết bị');
      if (editingId) {
        const c = cookies.find(x => x.id === editingId);
        if (c) { c.name = name; c.value = value; }
      } else {
        cookies.push({ id: uid(), name, value, active: true });
        cookies.forEach(x => { if (x.id !== cookies[cookies.length - 1].id) x.active = false; });
      }
      saveCookies();
      $('#cookieModal').classList.add('hidden');
      renderCookieList();
      loadAll();
    } catch (e) { $('#cookieError').textContent = e.message; }
  });

  /* ---------------- API ---------------- */
  async function api(path, body) {
    const r = await fetch(path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok || data.ok === false) throw new Error(data.error || `HTTP ${r.status}`);
    return data;
  }

  async function loadCookieEntry(c) {
    const key = c.id;
    status(`Đang tải ${c.name}…`);
    try {
      const res = await api('/api/session', { cookie: c.value });
      c.deviceCount = res.devices?.length || 0;
      sessions.set(key, {
        devices: res.devices || [], session: res.session,
        cookieName: c.name, cookie: c.value, error: res.error || null,
      });
    } catch (e) {
      sessions.set(key, { devices: [], session: null, cookieName: c.name, cookie: c.value, error: e.message });
    }
    saveCookies();
  }

  async function loadAll() {
    if (!cookies.length) { renderGrid(); status('Sẵn sàng'); return; }
    await Promise.all(cookies.map(loadCookieEntry));
    renderCookieList(); renderGrid(); status('Đã tải xong');
  }
  $('#refreshBtn').addEventListener('click', loadAll);
  $('#autoRefresh').addEventListener('change', (e) => {
    if (autoTimer) clearInterval(autoTimer);
    if (e.target.checked) autoTimer = setInterval(loadAll, 60000);
  });

  /* ---------------- device grid ---------------- */
  function renderGrid() {
    const q = $('#search').value.trim().toLowerCase();
    const cards = [];
    for (const c of cookies) {
      const s = sessions.get(c.id);
      if (!s) continue;
      if (s.error) {
        cards.push(`<div class="card"><div class="card-head"><div><div class="card-title">${esc(c.name)}</div><div class="card-sub">Lỗi</div></div></div><div class="screen"><div class="placeholder"><div>⚠️</div><div>${esc(s.error)}</div></div></div></div>`);
        continue;
      }
      for (const d of s.devices) {
        if (q && !(`${d.alias_name} ${d.device_id} ${c.name}`.toLowerCase().includes(q))) continue;
        cards.push(cardHtml(c, d, s.session && s.session.padCode === d.device_id ? s.session : null));
      }
    }
    grid.innerHTML = cards.join('');
    empty.style.display = cards.length ? 'none' : 'block';
    grid.style.display = cards.length ? 'grid' : 'none';
    bindCards();
  }
  $('#search').addEventListener('input', renderGrid);

  function cardHtml(cookie, device, session) {
    const id = device.service_id;
    const online = device.status === 1 && device.device_status !== 'offline';
    return `<div class="card" data-sid="${esc(id)}" data-cookie="${esc(cookie.id)}">
      <div class="card-head">
        <div style="min-width:0">
          <div class="card-title">${esc(device.alias_name || device.device_id)}</div>
          <div class="card-sub">${esc(cookie.name)} · ${esc(device.network_name || '')} · ${esc(device.device_id)}</div>
        </div>
        <span class="badge-status ${online ? '' : 'off'}">${online ? 'Online' : 'Offline'}</span>
      </div>
      <div class="screen" data-screen="${esc(id)}">
        <div class="placeholder"><div class="spinner"></div><div>Đang kết nối stream…</div></div>
      </div>
      <div class="card-ctrl">
        <button class="btn small" data-cmd="home">⌂ Home</button>
        <button class="btn small" data-cmd="back">← Back</button>
        <button class="btn small" data-cmd="menu">☰ Menu</button>
        <input class="text-input" placeholder="Gõ chữ…">
        <button class="btn small" data-cmd="text">Gửi</button>
      </div>
    </div>`;
  }

  function bindCards() {
    grid.querySelectorAll('.card').forEach(card => {
      const sid = card.dataset.sid;
      const cookieId = card.dataset.cookie;
      const s = sessions.get(cookieId);
      const session = s?.session;
      const screen = card.querySelector('.screen');
      if (!session) {
        screen.innerHTML = '<div class="placeholder"><div>⚠️</div><div>Không lấy được session. Bấm “Tải lại”.</div></div>';
        return;
      }
      startPlayer(card, sid, session);
      card.querySelectorAll('[data-cmd]').forEach(b => b.addEventListener('click', () => {
        const frame = frames.get(sid);
        if (!frame) return;
        const cmd = b.dataset.cmd;
        const send = (data) => frame.contentWindow?.postMessage({ __ugctl: true, ...data }, '*');
        if (cmd === 'home') send({ type: 'key', code: 172 });
        else if (cmd === 'back') send({ type: 'key', code: 158 });
        else if (cmd === 'menu') send({ type: 'key', code: 139 });
        else if (cmd === 'text') {
          const input = card.querySelector('.text-input');
          if (input.value) { send({ type: 'text', text: input.value }); input.value = ''; }
        }
      }));
      bindTouch(screen, sid);
    });
  }

  function deviceInfoFrom(session) {
    const info = session.resultInfo || {};
    return {
      padCode: session.padCode || info.padCode || '',
      resultCode: 0,
      resultInfo: {
        sessionId: info.sessionId || '',
        userId: info.userId ?? -1,
        gateway: info.gateway || {},
        merchantInfo: info.merchantInfo || {},
        webControlList: info.webControlList || [],
        controlList: info.controlList || [],
        webRtcControlList: [], remoteList: [],
        streamModeList: ['4'], h5RuleList: [],
      },
    };
  }

  function startPlayer(card, sid, session) {
    if (frames.has(sid)) return;
    const screen = card.querySelector('.screen');
    screen.innerHTML = `<iframe class="player-frame" data-frame="${esc(sid)}" src="/player.html" title="Player ${esc(sid)}" allow="autoplay; fullscreen"></iframe>`;
    const frame = screen.querySelector('iframe');
    frames.set(sid, frame);
    frame.addEventListener('load', () => {
      frame.contentWindow?.postMessage({ __ugctl: true, type: 'start', session }, '*');
    });
  }

  function bindTouch(screen, sid) {
    const pointers = new Map();
    const frame = frames.get(sid);
    const send = (action, points) => {
      frame?.contentWindow?.postMessage({ __ugctl: true, type: 'touch', action, points }, '*');
    };
    const pos = (e) => {
      const r = screen.getBoundingClientRect();
      return { x: Math.round((e.clientX - r.left) / r.width * 720), y: Math.round((e.clientY - r.top) / r.height * 1280) };
    };
    screen.addEventListener('pointerdown', (e) => {
      const p = pos(e); pointers.set(e.pointerId, p);
      send(0, [...pointers.values()]);
    });
    screen.addEventListener('pointermove', (e) => {
      if (!pointers.has(e.pointerId)) return;
      pointers.set(e.pointerId, pos(e));
      send(2, [...pointers.values()]);
    });
    const up = (e) => {
      if (!pointers.has(e.pointerId)) return;
      pointers.set(e.pointerId, pos(e));
      send(1, [...pointers.values()]);
      pointers.delete(e.pointerId);
    };
    screen.addEventListener('pointerup', up);
    screen.addEventListener('pointercancel', up);
  }

  /* messages from player iframes */
  window.addEventListener('message', (e) => {
    const d = e.data;
    if (!d || d.__ugplayer !== true) return;
    if (d.type === 'fatal' || d.type === 'error') {
      status('Player: ' + (d.data?.message || d.data?.code || 'lỗi'));
    }
  });

  /* ---------------- init ---------------- */
  renderCookieList();
  loadAll();
})();
