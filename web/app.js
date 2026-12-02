(() => {
  'use strict';

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
  const icon = (name, cls = '') => `<svg class="${cls}"><use href="#i-${name}"/></svg>`;
  const fmtNum = (n) => n >= 1000 ? (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k' : String(n || 0);

  function isMobileDevice() {
    const ua = navigator.userAgent || '';
    if (/Android|iPhone|iPad|iPod|Mobile|Windows Phone|Opera Mini/i.test(ua)) return true;
    // iPadOS reports Macintosh but exposes touch points.
    if (/Macintosh/i.test(ua) && (navigator.maxTouchPoints || 0) > 1) return true;
    const coarse = window.matchMedia?.('(pointer: coarse)').matches;
    const fine = window.matchMedia?.('(pointer: fine)').matches;
    return Boolean(coarse && !fine);
  }

  const state = {
    config: {}, sessions: [], session: null, commands: [],
    busy: false, controller: null, pendingFiles: [],
    slashItems: [], slashIndex: 0, slashOpen: false,
    live: null, liveRaw: '', liveThought: '', toolCards: new Map(),
    currentToolsTab: 'tools',
  };

  /* ------------------------------------------------------------------ API */
  async function api(path, options = {}) {
    const res = await fetch(path, {
      headers: { 'Content-Type': 'application/json' },
      ...options,
    });
    let data = {};
    try { data = await res.json(); } catch (_) { /* empty */ }
    if (!res.ok || data.ok === false) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  let toastTimer;
  function toast(message, ms = 2600) {
    const el = $('#toast');
    el.textContent = message;
    el.classList.remove('hidden');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add('hidden'), ms);
  }

  /* ------------------------------------------------------------- markdown */
  function renderMarkdown(src) {
    const stash = [];
    let work = String(src || '').replace(/```([^\n]*)\n([\s\S]*?)```/g, (_m, lang, code) => {
      const key = `\u0001${stash.length}\u0001`;
      stash.push(`<pre><span class="lang">${esc(lang.trim())}</span><code>${esc(code.replace(/\n$/, ''))}</code></pre>`);
      return '\n' + key + '\n';
    });
    const lines = esc(work).split('\n');
    const inline = (s) => {
      s = s.replace(/`([^`]+)`/g, (_m, code) => {
        const key = `\u0001${stash.length}\u0001`;
        stash.push(`<code>${code}</code>`);
        return key;
      });
      s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_m, label, href) => {
        const safe = /^(https?:|mailto:|#|\/)/i.test(href) ? href : '#';
        return `<a href="${safe}" target="_blank" rel="noreferrer">${label}</a>`;
      });
      s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
      s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
      s = s.replace(/~~([^~]+)~~/g, '<del>$1</del>');
      return s;
    };
    const out = [];
    let mode = null;
    let buf = [];
    const flush = () => {
      if (mode === 'ul') out.push('<ul>' + buf.map((x) => `<li>${inline(x)}</li>`).join('') + '</ul>');
      else if (mode === 'ol') out.push('<ol>' + buf.map((x) => `<li>${inline(x)}</li>`).join('') + '</ol>');
      else if (mode === 'quote') out.push('<blockquote>' + buf.map(inline).join('<br>') + '</blockquote>');
      else if (mode === 'p') out.push('<p>' + buf.map(inline).join('<br>') + '</p>');
      mode = null;
      buf = [];
    };
    for (const raw of lines) {
      const line = raw.replace(/\s+$/, '');
      const stashMatch = line.match(/^\u0001(\d+)\u0001$/);
      if (stashMatch) { flush(); out.push(stash[Number(stashMatch[1])]); continue; }
      const heading = line.match(/^(#{1,3})\s+(.*)$/);
      if (heading) { flush(); const level = heading[1].length; out.push(`<h${level}>${inline(heading[2])}</h${level}>`); continue; }
      if (/^\s*[-*+]\s+/.test(line)) {
        if (mode !== 'ul') { flush(); mode = 'ul'; }
        buf.push(line.replace(/^\s*[-*+]\s+/, ''));
        continue;
      }
      if (/^\s*\d+\.\s+/.test(line)) {
        if (mode !== 'ol') { flush(); mode = 'ol'; }
        buf.push(line.replace(/^\s*\d+\.\s+/, ''));
        continue;
      }
      if (/^&gt;\s?/.test(line)) {
        if (mode !== 'quote') { flush(); mode = 'quote'; }
        buf.push(line.replace(/^&gt;\s?/, ''));
        continue;
      }
      if (/^(---+|\*\*\*+)$/.test(line)) { flush(); out.push('<hr>'); continue; }
      if (!line.trim()) { flush(); continue; }
      if (mode && mode !== 'p') flush();
      mode = 'p';
      buf.push(line);
    }
    flush();
    return out.join('\n').replace(/\u0001(\d+)\u0001/g, (_m, i) => stash[Number(i)] || '');
  }

  /* -------------------------------------------------------------- sessions */
  async function loadSessions() {
    const data = await api('/api/sessions');
    state.sessions = data.sessions || [];
    renderSessionList();
  }

  function renderSessionList() {
    const query = $('#searchInput').value.trim().toLowerCase();
    const list = $('#chatList');
    list.innerHTML = '';
    state.sessions.filter((s) => !query || (s.title || '').toLowerCase().includes(query)).forEach((s) => {
      const el = document.createElement('div');
      el.className = 'chat-item' + (state.session && s.id === state.session.id ? ' active' : '');
      el.innerHTML = `<svg style="width:16px;height:16px;color:var(--faint)"><use href="#i-bolt"/></svg>
        <span class="chat-title">${esc(s.title || 'New chat')}</span>
        <button class="icon-btn delete-chat" title="Delete chat">${icon('trash')}</button>`;
      el.addEventListener('click', () => loadSession(s.id));
      el.querySelector('.delete-chat').addEventListener('click', async (e) => {
        e.stopPropagation();
        if (!confirm('Xoá session này?')) return;
        await api('/api/session/' + s.id, { method: 'DELETE' });
        if (state.session && state.session.id === s.id) state.session = null;
        await loadSessions();
        if (!state.session) await newChat(false);
        toast('Đã xoá session');
      });
      list.appendChild(el);
    });
  }

  function stopAgent(silent = false) {
    const controller = state.controller;
    if (!controller) return;
    const sessionId = state.session?.id;
    state.controller = null;
    state.busy = false;
    controller.abort();
    updateSendButton();
    // Also cancel the generation server-side so the old chat really stops.
    if (sessionId) {
      fetch('/api/stop', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionId }),
        keepalive: true,
      }).catch(() => {});
    }
    if (!silent) toast('Đã dừng agent');
  }

  async function newChat(select = true) {
    stopAgent(true);
    const data = await api('/api/session/new', {
      method: 'POST',
      body: JSON.stringify({ title: 'New chat' }),
    });
    state.session = data.session;
    state.sessions.unshift(data.session);
    renderSessionList();
    if (select) renderMessages();
    return data.session;
  }

  async function loadSession(id) {
    // Only one agent runs at a time: switching chats stops the previous one and
    // resets the composer button for the newly selected session.
    if (!state.controller || state.session?.id !== id) stopAgent(true);
    const data = await api('/api/session/' + id);
    state.session = data.session;
    try {
      const list = await api('/api/sessions');
      state.sessions = list.sessions || [];
    } catch (_) { /* keep cached list */ }
    renderMessages();
    renderSessionList();
    closeSidebarOnMobile();
  }

  function closeSidebarOnMobile() {
    if (window.innerWidth <= 720) $('#app').classList.add('sidebar-closed');
  }

  /* --------------------------------------------------------------- render */
  function renderMessages() {
    const thread = $('#thread');
    thread.innerHTML = '';
    const session = state.session;
    if (!session || !session.messages || !session.messages.length) {
      thread.appendChild(buildEmpty());
    } else {
      session.messages.forEach((m) => thread.appendChild(renderStoredMessage(m)));
    }
    renderActivity(session ? session.activity || [] : []);
    updateTokenBadge(session ? session.totals : null);
    scrollBottom();
  }

  function buildEmpty() {
    const el = document.createElement('div');
    el.className = 'empty';
    el.innerHTML = `<div class="empty-mark">${icon('spark')}</div>
      <h1>What can I help with?</h1>
      <p>Ask anything, run tools, load a skill or type <code>/</code> for commands.</p>
      <div class="suggestions">
        <button class="suggestion" data-text="Giải thích codebase này và liệt kê các tool có sẵn.">Explore this workspace</button>
        <button class="suggestion" data-text="Viết một script Python gửi request tới API và in ra số token.">Write a Python script</button>
        <button class="suggestion" data-text="Liệt kê các skill, plugin và MCP server đang có.">List integrations</button>
      </div>`;
    el.querySelectorAll('.suggestion').forEach((btn) => {
      btn.addEventListener('click', () => {
        $('#prompt').value = btn.dataset.text;
        $('#prompt').dispatchEvent(new Event('input'));
        $('#prompt').focus();
      });
    });
    return el;
  }

  function renderStoredMessage(m) {
    const wrap = document.createElement('div');
    if (m.role === 'user') {
      wrap.className = 'msg user';
      const files = (m.attachments || []).map((a) => {
        if (isImage(a) && a.url) {
          return `<button class="image-chip" type="button" data-preview="${esc(a.url)}"
                    data-name="${esc(a.name || '')}"><img src="${esc(a.url)}" alt="${esc(a.name || 'image')}"></button>`;
        }
        return `<span class="file-chip">${icon('file')}${esc(a.name || 'file')}</span>`;
      }).join('');
      wrap.innerHTML = `<div class="bubble">${esc(typeof m.content === 'string' ? m.content : JSON.stringify(m.content))}${files ? `<div class="files">${files}</div>` : ''}</div>`;
      wrap.querySelectorAll('[data-preview]').forEach((btn) => btn.addEventListener('click', () =>
        openLightbox(btn.dataset.preview, btn.dataset.name)));
      return wrap;
    }
    wrap.className = 'msg assistant';
    const thought = m.reasoning
      ? `<details class="thought"><summary>${icon('brain')}<span>Thought process</span></summary><div class="thought-body">${esc(m.reasoning)}</div></details>` : '';
    const tools = (m.tool_calls || []).map((call) => {
      const result = (m.tool_results || []).find((r) => r.id === call.id);
      const label = describeArgs(call.name, call.arguments);
      const status = call.status === 'error' ? 'error' : 'ok';
      return `<details class="tool-card ${status}"><summary>
          <span class="tool-dot"></span>${icon('terminal')}
          <span class="tool-name">${esc(call.name)}</span>
          <span class="tool-label">${esc(label)}</span>
          <span class="tool-meta">${call.duration_ms || 0}ms</span>
        </summary><pre>${esc(result ? result.content : JSON.stringify(call.arguments, null, 2))}</pre></details>`;
    }).join('');
    wrap.innerHTML = `<div class="msg-head"><span class="dot"></span><span>Assistant</span></div>
      ${thought}${tools}<div class="md">${renderMarkdown(m.content || '')}</div>
      <div class="msg-actions"><button title="Copy">${icon('copy')}</button><button title="Regenerate">${icon('refresh')}</button></div>`;
    wrap.querySelector('.msg-actions button').addEventListener('click', async () => {
      await navigator.clipboard.writeText(m.content || '');
      toast('Đã copy');
    });
    wrap.querySelectorAll('.msg-actions button')[1].addEventListener('click', () => {
      $('#prompt').value = 'Hãy trả lời lại câu trước, chi tiết hơn.';
      $('#prompt').dispatchEvent(new Event('input'));
      $('#prompt').focus();
    });
    return wrap;
  }

  function describeArgs(name, args) {
    if (args && typeof args === 'object') {
      for (const key of ['command', 'path', 'pattern', 'query', 'url', 'id', 'prompt', 'name']) {
        if (args[key]) return String(args[key]).replace(/\n/g, ' ').slice(0, 90);
      }
    }
    return name || '';
  }

  function createLiveMessage() {
    const wrap = document.createElement('div');
    wrap.className = 'msg assistant';
    wrap.innerHTML = `<div class="msg-head"><span class="dot"></span><span>Assistant</span><span class="live-status">Đang kết nối…</span></div>
      <details class="thought hidden"><summary>${icon('brain')}<span>Thought process</span></summary><div class="thought-body"></div></details>
      <div class="tools"></div><div class="md cursor"></div>
      <div class="msg-actions"><button title="Copy">${icon('copy')}</button></div>`;
    return wrap;
  }

  /* ------------------------------------------------------------ transport */
  function scrollBottom(force = false) {
    const el = $('#scroll');
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < 140;
    if (force || near) el.scrollTop = el.scrollHeight;
  }

  async function sendMessage(text, attachments = []) {
    if (state.busy) return;
    if (!state.session) await newChat(false);
    const sessionId = state.session.id;
    $('#emptyState')?.remove();
    const live = createLiveMessage();
    $('#thread').appendChild(live);
    state.live = live;
    state.liveRaw = '';
    state.liveThought = '';
    state.toolCards.clear();
    const controller = new AbortController();
    state.controller = controller;
    state.busy = true;
    updateSendButton();

    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionId, text, attachments }),
        signal: controller.signal,
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || `HTTP ${res.status}`);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buffer.indexOf('\n\n')) >= 0) {
          const chunk = buffer.slice(0, idx);
          buffer = buffer.slice(idx + 2);
          handleSSEChunk(chunk);
        }
      }
      if (buffer.trim()) handleSSEChunk(buffer);
    } catch (err) {
      if (err.name !== 'AbortError') {
        const banner = document.createElement('div');
        banner.className = 'error-banner';
        banner.textContent = 'Lỗi: ' + err.message;
        live.insertBefore(banner, live.querySelector('.md'));
      }
    } finally {
      if (state.controller === controller) {
        state.busy = false;
        state.controller = null;
      }
      if (state.live === live) state.live = null;
      updateSendButton();
      live.querySelector('.md')?.classList.remove('cursor');
      live.querySelector('.live-status')?.remove();
      // Switching chats mid-run must not pull the old conversation back into view.
      if (state.session?.id === sessionId) await loadSession(sessionId);
      else await loadSessions().catch(() => {});
      scrollBottom(true);
    }
  }

  function handleSSEChunk(chunk) {
    let eventName = 'message';
    let dataText = '';
    chunk.split('\n').forEach((line) => {
      if (line.startsWith('event:')) eventName = line.slice(6).trim();
      else if (line.startsWith('data:')) dataText += line.slice(5).trim();
    });
    if (!dataText) return;
    let data;
    try { data = JSON.parse(dataText); } catch (_) { return; }
    dispatchEvent(eventName, data);
  }

  function dispatchEvent(kind, data) {
    const live = state.live;
    if (!live) return;
    const md = live.querySelector('.md');
    const thought = live.querySelector('.thought');
    const status = live.querySelector('.live-status');
    switch (kind) {
      case 'status':
        if (status) status.textContent = data.text || '';
        break;
      case 'token':
        state.liveRaw += data.delta || '';
        if (md) md.innerHTML = renderMarkdown(state.liveRaw);
        scrollBottom();
        break;
      case 'reasoning': {
        state.liveThought += data.delta || '';
        if (thought) {
          thought.classList.remove('hidden');
          thought.classList.add('live');
          thought.querySelector('.thought-body').textContent = state.liveThought;
        }
        scrollBottom();
        break;
      }
      case 'tool_start': {
        const card = document.createElement('details');
        card.className = 'tool-card';
        card.open = true;
        card.innerHTML = `<summary><span class="tool-dot"></span>${icon('terminal')}
          <span class="tool-name">${esc(data.name)}</span>
          <span class="tool-label">${esc(data.label || describeArgs(data.name, data.args))}</span>
          <span class="tool-meta">running…</span></summary><pre>Running…</pre>`;
        live.querySelector('.tools').appendChild(card);
        state.toolCards.set(data.id, card);
        pushActivity({ type: 'tool_start', name: data.name, label: data.label, ts: Date.now() / 1000 });
        scrollBottom();
        break;
      }
      case 'tool_end': {
        const card = state.toolCards.get(data.id);
        if (card) {
          card.classList.add(data.error ? 'error' : 'ok');
          card.querySelector('.tool-meta').textContent = (data.duration_ms || 0) + 'ms';
          card.querySelector('pre').textContent = data.result || '';
        }
        pushActivity({ type: 'tool_end', name: data.name, error: data.error, duration_ms: data.duration_ms, ts: Date.now() / 1000 });
        break;
      }
      case 'question': {
        const q = document.createElement('div');
        q.className = 'question-card';
        q.innerHTML = (data.questions || []).map((item, i) =>
          `<h4>${esc(item.question || item.header || 'Question')}</h4>` +
          (item.options || []).map((opt) => {
            const label = typeof opt === 'string' ? opt : (opt.label || opt.description || '');
            return `<button data-answer="${esc(label)}">${esc(label)}</button>`;
          }).join('')).join('');
        q.querySelectorAll('button').forEach((btn) => btn.addEventListener('click', () => {
          $('#prompt').value = btn.dataset.answer;
          $('#prompt').dispatchEvent(new Event('input'));
          $('#prompt').focus();
        }));
        live.querySelector('.tools').appendChild(q);
        break;
      }
      case 'todos': {
        const todos = Array.isArray(data.todos) ? data.todos : [];
        pushActivity({
          type: 'todos', ts: Date.now() / 1000,
          text: todos.map((t) => `[${t.status || 'pending'}] ${t.content || ''}`).join(', '),
        });
        break;
      }
      case 'usage':
        updateTokenBadge(data.totals);
        state.live.dataset.usage = JSON.stringify(data.totals || {});
        break;
      case 'error': {
        const banner = document.createElement('div');
        banner.className = 'error-banner';
        banner.textContent = data.message || 'Unknown error';
        live.insertBefore(banner, md);
        pushActivity({ type: 'error', text: data.message, ts: Date.now() / 1000 });
        break;
      }
      case 'done':
        if (md) md.innerHTML = renderMarkdown((data.message && data.message.content) || state.liveRaw);
        pushActivity({ type: 'done', ts: Date.now() / 1000 });
        break;
      default:
        if (data.text) pushActivity({ type: kind, text: data.text, ts: Date.now() / 1000 });
    }
  }

  function updateTokenBadge(totals) {
    const t = totals || {};
    const total = Number(t.total_tokens || 0);
    $('#tokenText').textContent = total
      ? `${fmtNum(t.prompt_tokens)} / ${fmtNum(t.completion_tokens)} · ${fmtNum(total)} tok`
      : '0 tokens';
  }

  /* -------------------------------------------------------------- activity */
  function renderActivity(items) {
    const body = $('#activityBody');
    body.innerHTML = '';
    items.forEach((item) => pushActivity(item, body));
  }

  function pushActivity(item, target) {
    const body = target || $('#activityBody');
    if (!body) return;
    const map = {
      tool_start: ['terminal', 'Tool started', item.label || item.name || ''],
      tool_end: ['check', `Tool ${item.error ? 'failed' : 'done'}`, `${item.name || ''}${item.duration_ms ? ' · ' + item.duration_ms + 'ms' : ''}`],
      error: ['alert', 'Error', item.text || ''],
      done: ['spark', 'Turn complete', ''],
      token: ['spark', 'Streaming', ''],
      reasoning: ['brain', 'Thinking', ''],
      todos: ['check', 'Todo list updated', item.text || ''],
    };
    const [ic, title, text] = map[item.type] || ['bolt', item.type || 'event', item.text || ''];
    const row = document.createElement('div');
    row.className = 'event-row';
    row.innerHTML = `<div class="ev-icon">${icon(ic)}</div><div class="ev-body">
      <div class="ev-title">${esc(title)}</div>
      ${text ? `<div class="ev-text">${esc(String(text).slice(0, 400))}</div>` : ''}
      <div class="ev-time">${item.ts ? new Date(item.ts * 1000).toLocaleTimeString() : ''}</div></div>`;
    body.prepend(row);
    while (body.children.length > 120) body.lastChild.remove();
  }

  /* --------------------------------------------------------------- composer */
  function updateSendButton() {
    const btn = $('#sendBtn');
    btn.disabled = !state.busy && !$('#prompt').value.trim() && !state.pendingFiles.length;
    btn.classList.toggle('stop', state.busy);
    btn.title = state.busy ? 'Stop agent' : 'Send message';
    btn.setAttribute('aria-label', btn.title);
    btn.innerHTML = state.busy ? icon('stop') : icon('send');
  }

  function autoGrow() {
    const el = $('#prompt');
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, 190) + 'px';
  }

  function submit() {
    if (state.busy) return;
    const text = $('#prompt').value.trim();
    if (!text && !state.pendingFiles.length) return;
    const attachments = state.pendingFiles.map((f) => ({
      name: f.name, path: f.path, size: f.size, type: f.type, inline: f.inline,
      data_url: f.data_url, detail: f.detail, url: f.url,
    }));
    $('#prompt').value = '';
    state.pendingFiles = [];
    renderAttachments();
    autoGrow();
    updateSendButton();
    hideSlash();
    sendMessage(text, attachments);
  }

  function renderAttachments() {
    const row = $('#attachRow');
    row.innerHTML = '';
    state.pendingFiles.forEach((file, index) => {
      const image = isImage(file);
      const chip = document.createElement('div');
      chip.className = 'attach-chip' + (image ? ' image' : '');
      const thumb = image && file.url
        ? `<img src="${esc(file.url)}" alt="" data-preview="${esc(file.url)}"
             data-name="${esc(file.name || '')}">`
        : icon('file');
      chip.innerHTML = `${thumb}<span>${esc(file.name)}</span><button>${icon('close')}</button>`;
      const preview = chip.querySelector('img[data-preview]');
      if (preview) preview.addEventListener('click', () => openLightbox(preview.dataset.preview, preview.dataset.name));
      chip.querySelector('button').addEventListener('click', () => {
        state.pendingFiles.splice(index, 1);
        renderAttachments();
        updateSendButton();
      });
      row.appendChild(chip);
    });
  }

  function isImage(file) {
    const value = String(file && (file.type || file.name) || '').toLowerCase();
    return value.startsWith('image/') || /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(value);
  }

  function openLightbox(url, name = '') {
    const box = $('#lightbox');
    if (!box || !url) return;
    $('#lightboxImg').src = url;
    $('#lightboxImg').alt = name || 'Image preview';
    box.classList.remove('hidden');
  }

  function closeLightbox() {
    const box = $('#lightbox');
    if (box) { box.classList.add('hidden'); $('#lightboxImg').removeAttribute('src'); }
  }

  function readAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
  }

  // Large photos make the JSON session huge. Downscale on the client before
  // upload (animated GIFs and already-small images are left untouched).
  function prepareImage(file) {
    // Always resolves: if canvas is unsupported/slow, send the original file.
    return new Promise((resolve) => {
      let done = false;
      const finish = (value) => { if (!done) { done = true; resolve(value || file); } };
      setTimeout(() => finish(file), 4000);
      try {
        if (file.type === 'image/gif' || file.size < 400_000 || typeof Image === 'undefined') {
          finish(file);
          return;
        }
        const url = URL.createObjectURL(file);
        const img = new Image();
        img.onload = () => {
          try {
            const scale = Math.min(1, 1600 / Math.max(img.width, img.height));
            if (scale === 1) { URL.revokeObjectURL(url); finish(file); return; }
            const canvas = document.createElement('canvas');
            canvas.width = Math.round(img.width * scale);
            canvas.height = Math.round(img.height * scale);
            canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
            if (typeof canvas.toBlob !== 'function') { URL.revokeObjectURL(url); finish(file); return; }
            canvas.toBlob((blob) => { URL.revokeObjectURL(url); finish(blob); }, 'image/jpeg', 0.85);
          } catch (err) { URL.revokeObjectURL(url); finish(file); }
        };
        img.onerror = () => { URL.revokeObjectURL(url); finish(file); };
        img.src = url;
      } catch (err) { finish(file); }
    });
  }

  async function uploadFiles(files) {
    if (!files.length) return;
    const incoming = Array.from(files).filter((f) => {
      if (!f.size) { toast(`Bỏ qua ${f.name}: file rỗng`); return false; }
      if (f.size > 8 * 1024 * 1024) { toast(`Bỏ qua ${f.name}: ảnh tối đa 8 MB`); return false; }
      return true;
    });
    if (!incoming.length) return;
    toast('Đang đính kèm…');
    try {
      const payload = await Promise.all(incoming.map(async (f) => {
        let prepared = f;
        if (f.type.startsWith('image/')) {
          try { prepared = await prepareImage(f); } catch (err) { prepared = f; }
        }
        const data = await readAsBase64(prepared);
        if (!data) toast(`Cảnh báo: không đọc được ${f.name}`);
        return {
          name: f.name,
          type: prepared.type || f.type || 'application/octet-stream',
          data,
        };
      }));
      const res = await api('/api/upload', {
        method: 'POST',
        body: JSON.stringify({ session_id: state.session ? state.session.id : 'shared', files: payload }),
      });
      state.pendingFiles.push(...(res.files || []));
      renderAttachments();
      updateSendButton();
      toast(`Đã đính kèm ${res.files.length} file`);
    } catch (err) {
      toast('Upload lỗi: ' + err.message, 5000);
    }
  }

  /* ----------------------------------------------------------- slash menu */
  function showSlash(query = '') {
    const term = query.toLowerCase();
    state.slashItems = state.commands.filter((c) =>
      !term || c.id.toLowerCase().includes(term) || c.label.toLowerCase().includes(term));
    state.slashIndex = 0;
    state.slashOpen = state.slashItems.length > 0;
    const menu = $('#slashMenu');
    if (!state.slashOpen) { menu.classList.add('hidden'); return; }
    menu.innerHTML = `<div class="slash-title">Commands &amp; skills</div>` + state.slashItems.map((c, i) =>
      `<div class="slash-item ${i === 0 ? 'active' : ''}" data-id="${esc(c.id)}">
        <span class="cmd">${esc(c.id)}</span><span class="desc">${esc(c.description || c.label)}</span></div>`).join('');
    menu.classList.remove('hidden');
    menu.querySelectorAll('.slash-item').forEach((el, i) => {
      el.addEventListener('mouseenter', () => { state.slashIndex = i; markSlash(); });
      el.addEventListener('click', () => runSlash(state.slashItems[i].id));
    });
  }

  function hideSlash() { $('#slashMenu').classList.add('hidden'); state.slashOpen = false; }

  function markSlash() {
    $$('#slashMenu .slash-item').forEach((el, i) => el.classList.toggle('active', i === state.slashIndex));
  }

  function runSlash(id) {
    hideSlash();
    const input = $('#prompt');
    input.value = '';
    autoGrow();
    updateSendButton();
    switch (id) {
      case '/new': newChat(); break;
      case '/clear':
        if (confirm('Xoá cuộc trò chuyện hiện tại?')) {
          const old = state.session && state.session.id;
          newChat().then(() => { if (old) api('/api/session/' + old, { method: 'DELETE' }).then(loadSessions).catch(() => {}); });
        }
        break;
      case '/settings': openSettings(); break;
      case '/model': openModelMenu(); break;
      case '/tools': openTools(); break;
      case '/usage': {
        const t = state.session && state.session.totals || {};
        toast(`Prompt ${fmtNum(t.prompt_tokens)} · Completion ${fmtNum(t.completion_tokens)} · Total ${fmtNum(t.total_tokens)}`);
        break;
      }
      case '/help':
        input.value = 'Hãy liệt kê các tool bạn có, các lệnh "/" và cách dùng skill, MCP, plugin.';
        input.dispatchEvent(new Event('input'));
        input.focus();
        break;
      default:
        input.value = `Dùng skill ${id.slice(1)} để hỗ trợ tôi: `;
        input.dispatchEvent(new Event('input'));
        input.focus();
    }
  }

  /* -------------------------------------------------------------- settings */
  async function loadConfig() {
    const data = await api('/api/config');
    state.config = data.config || {};
    applyTheme(state.config.theme || 'dark');
    $('#modelLabel').textContent = state.config.model || 'Select a model';
  }

  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme === 'light' ? 'light' : 'dark';
    $('#themeBtn').innerHTML = icon(theme === 'light' ? 'moon' : 'sun');
  }

  function openSettings() {
    const c = state.config;
    $('#cfgBase').value = c.base_url || '';
    $('#cfgKey').value = c.api_key || '';
    $('#cfgModel').value = c.model || '';
    $('#cfgModelName').value = c.model_name || 'Assistant';
    $('#cfgTemp').value = c.temperature ?? 0.7;
    $('#cfgMaxTokens').value = c.max_tokens ?? 8192;
    $('#cfgLoops').value = c.max_iterations ?? 30;
    $('#cfgCwd').value = c.cwd || '';
    $('#cfgExtra').value = c.system_prompt_extra || '';
    $('#cfgTheme').value = c.theme || 'dark';
    $('#connStatus').textContent = c.has_api_key ? 'API key đã được lưu.' : 'Chưa có API key.';
    openModal('settingsModal');
  }

  async function saveSettings() {
    const config = {
      base_url: $('#cfgBase').value.trim().replace(/\/$/, ''),
      api_key: $('#cfgKey').value.trim(),
      model: $('#cfgModel').value.trim(),
      model_name: $('#cfgModelName').value.trim() || 'Assistant',
      temperature: Number($('#cfgTemp').value || 0.7),
      max_tokens: Number($('#cfgMaxTokens').value || 8192),
      max_iterations: Number($('#cfgLoops').value || 30),
      cwd: $('#cfgCwd').value.trim(),
      system_prompt_extra: $('#cfgExtra').value,
      theme: $('#cfgTheme').value,
    };
    try {
      const res = await api('/api/config', { method: 'POST', body: JSON.stringify({ config }) });
      state.config = res.config;
      applyTheme(state.config.theme);
      $('#modelLabel').textContent = state.config.model || 'Select a model';
      closeModals();
      toast('Đã lưu cấu hình');
    } catch (err) { toast('Lỗi: ' + err.message); }
  }

  /* ---------------------------------------------------------- model picker */
  async function openModelMenu() {
    const menu = $('#modelMenu');
    menu.innerHTML = `<button class="model-row" data-model="">Custom…</button>`;
    menu.classList.remove('hidden');
    try {
      const res = await api('/api/models');
      const models = res.models || [];
      menu.innerHTML = models.length
        ? models.map((m) => `<button class="model-row" data-model="${esc(m)}">${icon('spark')}<span>${esc(m)}</span></button>`).join('')
        : `<div class="popover-note">Không lấy được model. Kiểm tra Base URL / API key trong Settings.</div>`;
      menu.querySelectorAll('.model-row').forEach((btn) => btn.addEventListener('click', async () => {
        const model = btn.dataset.model;
        if (!model) { menu.classList.add('hidden'); openSettings(); return; }
        await api('/api/config', { method: 'POST', body: JSON.stringify({ config: { model } }) });
        state.config.model = model;
        $('#modelLabel').textContent = model;
        menu.classList.add('hidden');
        toast('Đã chọn model: ' + model);
      }));
    } catch (err) {
      menu.innerHTML = `<div class="popover-note">${esc(err.message)}</div>`;
    }
  }

  /* ----------------------------------------------------------- tools modal */
  async function openTools() {
    openModal('toolsModal');
    await renderToolsTab(state.currentToolsTab);
  }

  async function renderToolsTab(tab) {
    state.currentToolsTab = tab;
    $$('#toolTabs button').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
    const body = $('#toolsBody');
    body.innerHTML = '<div class="empty-note">Đang tải…</div>';
    try {
      if (tab === 'tools') {
        const res = await api('/api/tools');
        body.innerHTML = `<div class="row-meta">${res.count} tools available</div>` +
          res.tools.map((t) => `<div class="list-row"><div class="row-title">${icon('terminal')}${esc(t.name)}</div>
            <div class="row-meta">${esc(t.description || '')}</div></div>`).join('');
      } else if (tab === 'skills') {
        const res = await api('/api/skills');
        body.innerHTML = res.skills.length ? res.skills.map((s) =>
          `<div class="list-row"><div class="row-title">${icon('spark')}${esc(s.name)}</div>
            <div class="row-meta">${esc(s.description || '')}</div>
            <div class="row-meta">/${esc(s.id)}</div></div>`).join('')
          : '<div class="empty-note">Chưa có skill. Tạo skills/&lt;name&gt;/SKILL.md.</div>';
      } else if (tab === 'plugins') {
        const res = await api('/api/plugins');
        body.innerHTML = res.plugins.length ? res.plugins.map((p) =>
          `<div class="list-row"><div class="row-title">${icon('tools')}${esc(p.name)}
            ${p.error ? '<span class="pill">error</span>' : '<span class="pill">loaded</span>'}</div>
            <div class="row-meta">${esc(p.description || '')}</div>
            ${p.error ? `<div class="row-error">${esc(p.error)}</div>` : ''}</div>`).join('')
          : '<div class="empty-note">Chưa có plugin. Tạo file .py trong plugins/.</div>';
      } else {
        const res = await api('/api/mcp');
        body.innerHTML = res.servers.length ? res.servers.map((s) =>
          `<div class="list-row"><div class="row-title">${icon('bolt')}${esc(s.name)}
            <span class="pill">${esc(s.mode)}</span></div>
            <div class="row-meta">${(s.tools || []).length} tools${s.error ? ' · lỗi: ' + esc(s.error) : ''}</div></div>`).join('')
          : '<div class="empty-note">Chưa có MCP server. Cấu hình trong mcp.json.</div>';
      }
    } catch (err) { body.innerHTML = `<div class="empty-note">${esc(err.message)}</div>`; }
  }

  /* --------------------------------------------------------------- modals */
  function openModal(id) {
    closeModals();
    $('#' + id).classList.remove('hidden');
    $('#backdrop').classList.remove('hidden');
  }
  function closeModals() {
    ['settingsModal', 'toolsModal'].forEach((id) => $('#' + id).classList.add('hidden'));
    $('#backdrop').classList.add('hidden');
    $('#activityDrawer').classList.add('hidden');
    $('#modelMenu').classList.add('hidden');
    $('#fileMenu').classList.add('hidden');
  }

  /* ---------------------------------------------------------------- events */
  function bind() {
    $('#newChatBtn').addEventListener('click', () => newChat(true));
    $('#searchInput').addEventListener('input', renderSessionList);
    $('#sendBtn').addEventListener('click', () => {
      // Same button: send when idle, stop the running agent when busy.
      if (state.busy) stopAgent();
      else submit();
    });
    $('#prompt').addEventListener('input', () => {
      autoGrow();
      updateSendButton();
      const value = $('#prompt').value;
      if (/^\/[^\s]*$/.test(value)) showSlash(value.slice(1)); else hideSlash();
    });
    $('#prompt').addEventListener('keydown', (e) => {
      if (state.slashOpen && ['ArrowDown', 'ArrowUp', 'Enter', 'Escape'].includes(e.key)) {
        if (e.key === 'ArrowDown') { state.slashIndex = (state.slashIndex + 1) % state.slashItems.length; markSlash(); e.preventDefault(); return; }
        if (e.key === 'ArrowUp') { state.slashIndex = (state.slashIndex - 1 + state.slashItems.length) % state.slashItems.length; markSlash(); e.preventDefault(); return; }
        if (e.key === 'Enter') { runSlash(state.slashItems[state.slashIndex].id); e.preventDefault(); return; }
        if (e.key === 'Escape') { hideSlash(); e.preventDefault(); return; }
      }
      // Mobile: Enter inserts a newline (send with the button).
      // Desktop: Enter sends, Shift+Enter inserts a newline.
      if (e.key === 'Enter' && !e.shiftKey && !isMobileDevice()) {
        e.preventDefault();
        submit();
      }
    });

    $('#attachBtn').addEventListener('click', (e) => {
      e.stopPropagation();
      $('#modelMenu').classList.add('hidden');
      $('#fileMenu').classList.toggle('hidden');
    });
    // Both menu items reuse the same file input: that path is known to work on
    // mobile browsers, where clicking a separate hidden input can be ignored.
    const pickFiles = (imagesOnly) => {
      const input = $('#fileInput');
      input.accept = imagesOnly ? 'image/*' : '';
      $('#fileMenu').classList.add('hidden');
      input.click();
    };
    $('#uploadOption').addEventListener('click', () => pickFiles(false));
    $('#imageOption').addEventListener('click', () => pickFiles(true));
    // Direct camera/images shortcut: no menu, works with one tap on mobile.
    $('#imageBtn')?.addEventListener('click', (e) => { e.stopPropagation(); pickFiles(true); });
    $('#modelOption').addEventListener('click', () => { $('#fileMenu').classList.add('hidden'); openModelMenu(); });
    $('#fileInput').addEventListener('change', (e) => { uploadFiles(e.target.files); e.target.value = ''; });
    $('#lightboxClose').addEventListener('click', closeLightbox);
    $('#lightbox').addEventListener('click', (e) => { if (e.target.id === 'lightbox') closeLightbox(); });
    document.addEventListener('click', (e) => {
      if (!e.target.closest('#fileMenu') && !e.target.closest('#attachBtn')) $('#fileMenu').classList.add('hidden');
      if (!e.target.closest('#modelMenu') && !e.target.closest('#modelBtn')) $('#modelMenu').classList.add('hidden');
    });
    // Esc interrupts the running agent, like the CLI shortcut.
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && state.busy) { stopAgent(); e.preventDefault(); }
    });

    $('#modelBtn').addEventListener('click', openModelMenu);
    $('#settingsBtn').addEventListener('click', openSettings);
    $('#sideSettingsBtn').addEventListener('click', openSettings);
    $('#toolsBtn').addEventListener('click', openTools);
    $('#activityBtn').addEventListener('click', () => {
      const drawer = $('#activityDrawer');
      if (!drawer.classList.contains('hidden')) { drawer.classList.add('hidden'); return; }
      closeModals();
      drawer.classList.remove('hidden');
    });
    $('#themeBtn').addEventListener('click', async () => {
      const theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
      applyTheme(theme);
      state.config.theme = theme;
      try { await api('/api/config', { method: 'POST', body: JSON.stringify({ config: { theme } }) }); } catch (_) {}
    });
    $('#toggleKey').addEventListener('click', () => {
      const el = $('#cfgKey');
      el.type = el.type === 'password' ? 'text' : 'password';
      $('#toggleKey').innerHTML = icon(el.type === 'password' ? 'eye' : 'eye-off');
    });
    $('#saveConfigBtn').addEventListener('click', saveSettings);
    $('#testBtn').addEventListener('click', async () => {
      const status = $('#connStatus');
      status.textContent = 'Đang kiểm tra…';
      try {
        const res = await api('/api/test', {
          method: 'POST',
          body: JSON.stringify({ config: {
            base_url: $('#cfgBase').value.trim(), api_key: $('#cfgKey').value.trim(), model: $('#cfgModel').value.trim(),
          } }),
        });
        status.textContent = 'Kết nối OK: ' + (res.reply || '(empty)');
      } catch (err) { status.textContent = 'Lỗi: ' + err.message; }
    });
    $('#loadModelsBtn').addEventListener('click', async () => {
      try {
        await api('/api/config', { method: 'POST', body: JSON.stringify({ config: {
          base_url: $('#cfgBase').value.trim(), api_key: $('#cfgKey').value.trim(),
        } }) });
        const data = await api('/api/models');
        $('#modelList').innerHTML = (data.models || []).map((m) => `<option value="${esc(m)}"></option>`).join('');
        toast(`Đã tải ${data.models.length} model`);
      } catch (err) { toast('Lỗi: ' + err.message); }
    });
    $('#reloadBtn').addEventListener('click', async () => {
      await api('/api/reload', { method: 'POST', body: '{}' });
      state.commands = (await api('/api/commands')).commands || [];
      toast('Đã reload skills, plugins, MCP');
    });
    $$('[data-close]').forEach((btn) => btn.addEventListener('click', closeModals));
    $('#backdrop').addEventListener('click', closeModals);
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeLightbox(); });
    $$('#toolTabs button').forEach((btn) => btn.addEventListener('click', () => renderToolsTab(btn.dataset.tab)));

    $('#openSidebar').addEventListener('click', () => $('#app').classList.remove('sidebar-closed'));
    $('#closeSidebar').addEventListener('click', () => $('#app').classList.add('sidebar-closed'));
    $('#showSidebar').addEventListener('click', () => $('#app').classList.toggle('sidebar-closed'));
    $('#micBtn').addEventListener('click', () => {
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) { toast('Trình duyệt không hỗ trợ voice input'); return; }
      const rec = new SR();
      rec.lang = 'vi-VN';
      rec.onresult = (e) => {
        const text = e.results[0][0].transcript;
        $('#prompt').value = (($('#prompt').value || '') + ' ' + text).trim();
        $('#prompt').dispatchEvent(new Event('input'));
        $('#prompt').focus();
      };
      rec.start();
      toast('Đang nghe…');
    });
  }

  async function init() {
    bind();
    await loadConfig();
    state.commands = (await api('/api/commands')).commands || [];
    await loadSessions();
    if (state.sessions.length) await loadSession(state.sessions[0].id);
    else await newChat();
    updateSendButton();
  }

  init().catch((err) => toast('Khởi tạo lỗi: ' + err.message, 6000));
})();
