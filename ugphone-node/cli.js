#!/usr/bin/env node
'use strict';

const fs = require('fs');
const path = require('path');
const UG = require('./ugphone');

function loadCookie(arg) {
  if (!arg) {
    const candidates = ['cookie.json', '../cookie.json', 'docs.txt'];
    for (const c of candidates) {
      const p = path.resolve(c);
      if (fs.existsSync(p)) return JSON.parse(fs.readFileSync(p, 'utf8'));
    }
    throw new Error('Cần file cookie JSON. Dùng: node cli.js <cookie.json> <command>');
  }
  const p = path.resolve(arg);
  if (!fs.existsSync(p)) throw new Error(`Không tìm thấy file: ${p}`);
  return JSON.parse(fs.readFileSync(p, 'utf8'));
}

async function main() {
  const [cookieArg, cmd = 'devices', ...rest] = process.argv.slice(2);
  const cookie = loadCookie(cookieArg);
  const out = (v) => console.log(JSON.stringify(v, null, 2));

  switch (cmd) {
    case 'devices': {
      const res = await UG.deviceList(cookie);
      out(res);
      break;
    }
    case 'session': {
      if (rest[0]) {
        out(await UG.getSession(cookie, rest[0]));
      } else {
        const list = await UG.deviceList(cookie);
        const first = list?.data?.list?.[0];
        if (!first) throw new Error('Không có device nào');
        out({ selected: first, session: await UG.getSession(cookie, first.service_id) });
      }
      break;
    }
    case 'apply': {
      const list = await UG.deviceList(cookie);
      const sid = rest[0] || list?.data?.list?.[0]?.service_id;
      if (!sid) throw new Error('Không có device nào');
      out(await UG.actionDevice(cookie, sid, rest[1] || 'device_apply'));
      break;
    }
    case 'replace': {
      const list = await UG.deviceList(cookie);
      const sid = rest[0] || list?.data?.list?.[0]?.service_id;
      if (!sid) throw new Error('Không có device nào');
      out(await UG.replaceDevice(cookie, sid, rest[1]));
      break;
    }
    case 'remote': {
      const list = await UG.deviceList(cookie);
      const sid = rest[0] || list?.data?.list?.[0]?.service_id;
      if (!sid) throw new Error('Không có device nào');
      const session = await UG.getSession(cookie, sid);
      const dev = new UG.RemoteDevice(session.data || session, { debug: true });
      dev.on((event, data) => {
        if (event === 'message') console.log('[event]', data.type, data.sub, data.data.length);
      });
      await dev.connect();
      console.log('Đã kết nối remote:', dev.url);
      // keep alive 10s then close
      setTimeout(() => { dev.close(); process.exit(0); }, 10000);
      break;
    }
    case 'selfcheck': {
      // Verify sign/encrypt against known sample from docs.txt
      const nonce = 'wBZB4jr26Yt82';
      const ts = 1796202706;
      const id = cookie['UGPHONE-ID'];
      const token = cookie['UGPHONE-Token'];
      const sign = UG._internal.signRequest(ts, nonce, id, token);
      const enc = UG._internal.rsaEncrypt(cookie['UGPHONE-PUBLICKEY'], nonce);
      out({ sign, expected: 'd756c99f7b1bc60238981e5feced513f', encLen: enc.length });
      break;
    }
    default:
      console.error('Commands: devices | session [sid] | apply [sid] [action] | replace [sid] | remote [sid] | selfcheck');
      process.exit(1);
  }
}

main().catch((e) => { console.error('ERROR:', e.message); process.exit(1); });
