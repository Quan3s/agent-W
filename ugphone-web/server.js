'use strict';

/**
 * UGPhone Web - backend
 * - /api/session : cookie -> device list + device_apply session (proxy meows.vn)
 * - /api/action : reboot / replace device
 * - /vendor/* : proxy decoder assets from CDN (avoid CORS)
 * - static files from public/
 */

const http = require('http');
const fs = require('fs');
const path = require('path');
const UG = require('../ugphone-node/ugphone');

const PORT = Number(process.env.PORT || 8080);
const PUBLIC = path.join(__dirname, 'public');
const CDN = 'https://yunapp-static.cdn.bcebos.com/common/';
const ALLOWED_VENDOR = new Set([
  'Decoderv3.min.js', 'DecoderH264v3.min.js', 'ffmpeg.v2.min.js',
  'vcodec-wasm-v1.wasm', 'faad2.min.js', 'vcodec-faad-v1.wasm',
]);

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.json': 'application/json; charset=utf-8',
  '.wasm': 'application/wasm',
};

function send(res, status, body, headers = {}) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', ...headers });
  res.end(typeof body === 'string' ? body : JSON.stringify(body));
}

async function readJson(req) {
  let raw = '';
  for await (const chunk of req) raw += chunk;
  try { return JSON.parse(raw || '{}'); } catch { throw new Error('JSON không hợp lệ'); }
}

function parseCookie(input) {
  if (input && typeof input === 'object') return input;
  if (typeof input === 'string') {
    const text = input.trim();
    if (text.startsWith('{')) return JSON.parse(text);
    // raw cookie header: key=value; key2=value2
    const out = {};
    for (const part of text.split(';')) {
      const i = part.indexOf('=');
      if (i < 0) continue;
      const k = part.slice(0, i).trim();
      let v = part.slice(i + 1).trim();
      try { v = decodeURIComponent(v); } catch {}
      out[k] = v;
    }
    return out;
  }
  throw new Error('Cookie không hợp lệ');
}

async function handleApi(req, res, url) {
  const pathname = url.pathname;
  if (pathname === '/api/health') return send(res, 200, { ok: true });

  if (pathname === '/api/session' && req.method === 'POST') {
    const body = await readJson(req);
    const cookie = parseCookie(body.cookie);
    const list = await UG.deviceList(cookie);
    if (list.code !== 200) throw new Error(list.msg || `deviceList code=${list.code}`);
    const devices = (list.data?.list || []).map((d) => ({
      service_id: d.service_id,
      alias_name: d.alias_name,
      device_id: d.device_id,
      expire_time: d.expire_time,
      snapshot: d.snapshot,
      network_name: d.network_name,
      config_name: d.config_name,
      device_status: d.device_status,
      status: d.status,
    }));
    let session = null;
    let error = null;
    if (body.service_id || devices[0]) {
      try {
        const sid = body.service_id || devices[0].service_id;
        const s = await UG.getSession(cookie, sid);
        if (s.code === 200) session = s.data;
        else error = s.msg || `session code=${s.code}`;
      } catch (e) { error = e.message; }
    }
    return send(res, 200, { ok: true, devices, session, error });
  }

  if (pathname === '/api/action' && req.method === 'POST') {
    const body = await readJson(req);
    const cookie = parseCookie(body.cookie);
    const action = body.action || 'device_apply';
    let result;
    if (action === 'replace') result = await UG.replaceDevice(cookie, body.service_id, body.reason);
    else result = await UG.actionDevice(cookie, body.service_id, action);
    return send(res, 200, { ok: true, result });
  }

  return send(res, 404, { error: 'Not found' });
}

async function serveStatic(res, pathname) {
  let rel = decodeURIComponent(pathname);
  if (rel === '/' || rel === '') rel = '/index.html';
  const file = path.join(PUBLIC, path.normalize(rel).replace(/^(\.\.[/\\])+/, ''));
  if (!file.startsWith(PUBLIC)) return send(res, 403, { error: 'Forbidden' });
  try {
    const data = await fs.promises.readFile(file);
    send(res, 200, data, { 'Content-Type': MIME[path.extname(file)] || 'application/octet-stream' });
  } catch {
    send(res, 404, { error: 'Not found' });
  }
}

async function serveVendor(res, pathname) {
  const name = path.basename(pathname);
  if (name !== 'bgs-sdk.js' && !ALLOWED_VENDOR.has(name)) return send(res, 404, { error: 'Not found' });
  const local = path.join(PUBLIC, 'vendor', name);
  try {
    const data = await fs.promises.readFile(local);
    return send(res, 200, data, {
      'Content-Type': name.endsWith('.wasm') ? 'application/wasm' : 'application/javascript',
      'Cache-Control': 'public, max-age=86400',
    });
  } catch {}
  try {
    const r = await fetch(CDN + name);
    if (!r.ok) return send(res, 502, { error: `CDN ${r.status}` });
    const buf = Buffer.from(await r.arrayBuffer());
    await fs.promises.mkdir(path.join(PUBLIC, 'vendor'), { recursive: true });
    await fs.promises.writeFile(local, buf);
    return send(res, 200, buf, {
      'Content-Type': name.endsWith('.wasm') ? 'application/wasm' : 'application/javascript',
      'Cache-Control': 'public, max-age=86400',
    });
  } catch (e) {
    return send(res, 502, { error: e.message });
  }
}

const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, `http://${req.headers.host || 'localhost'}`);
    if (url.pathname.startsWith('/api/')) return await handleApi(req, res, url);
    if (url.pathname.startsWith('/vendor/')) return await serveVendor(res, url.pathname);
    return await serveStatic(res, url.pathname);
  } catch (e) {
    console.error('[server]', e);
    return send(res, 500, { error: e.message });
  }
});

server.listen(PORT, '0.0.0.0', () => {
  console.log(`UGPhone Web listening on http://0.0.0.0:${PORT}`);
});
