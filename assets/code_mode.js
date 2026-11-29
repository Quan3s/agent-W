// OpenCode-style Code Mode runtime.
// Python spawns this file with Node.js; tools.* calls are forwarded to Python
// over newline-delimited JSON on stdin/stdout.
'use strict';

const fs = require('fs');

const codePath = process.argv[2];
if (!codePath) {
  process.stdout.write(JSON.stringify({ type: 'done', ok: false, error: 'missing code file' }) + '\n');
  process.exit(1);
}
let code = '';
try { code = fs.readFileSync(codePath, 'utf8'); }
catch (e) {
  process.stdout.write(JSON.stringify({ type: 'done', ok: false, error: String(e) }) + '\n');
  process.exit(1);
}

let nextId = 1;
const pending = new Map();

function send(obj) {
  process.stdout.write(JSON.stringify(obj) + '\n');
}

function callTool(name, args) {
  return new Promise((resolve, reject) => {
    const id = nextId++;
    pending.set(id, { resolve, reject });
    send({ type: 'tool_call', id, tool: String(name), args: args || {} });
  });
}

const makeTool = (name) => (args) => callTool(name, args);

const groupProxy = (prefix) => new Proxy({}, {
  get(_target, prop) {
    if (prop === 'then' || prop === Symbol.toPrimitive || prop === Symbol.iterator) return undefined;
    if (typeof prop === 'symbol') return undefined;
    return makeTool(prefix + String(prop));
  },
});

const tools = new Proxy({}, {
  get(_target, prop) {
    if (prop === 'then' || prop === Symbol.toPrimitive || prop === Symbol.iterator) return undefined;
    if (typeof prop === 'symbol') return undefined;
    const name = String(prop);
    if (name === 'opencode' || name === 'openCode' || name === 'tools') return groupProxy('');
    if (name === 'mcp') return groupProxy('mcp__');
    return makeTool(name);
  },
});

let buffer = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => {
  buffer += chunk;
  let index;
  while ((index = buffer.indexOf('\n')) >= 0) {
    const line = buffer.slice(0, index);
    buffer = buffer.slice(index + 1);
    if (!line.trim()) continue;
    let msg;
    try { msg = JSON.parse(line); } catch (_) { continue; }
    if (msg.type !== 'tool_result') continue;
    const entry = pending.get(msg.id);
    if (!entry) continue;
    pending.delete(msg.id);
    if (msg.ok) entry.resolve(msg.result);
    else entry.reject(new Error(msg.error || 'tool call failed'));
  }
});
process.stdin.on('end', () => {
  for (const entry of pending.values()) entry.reject(new Error('runtime disconnected'));
  pending.clear();
});

const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const logs = [];
const stringify = (value) => {
  if (typeof value === 'string') return value;
  try { return JSON.stringify(value); } catch (_) { return String(value); }
};
const consoleShim = {
  log: (...args) => logs.push(args.map(stringify).join(' ')),
  info: (...args) => logs.push(args.map(stringify).join(' ')),
  warn: (...args) => logs.push('WARN ' + args.map(stringify).join(' ')),
  error: (...args) => logs.push('ERROR ' + args.map(stringify).join(' ')),
};

(async () => {
  try {
    const fn = new AsyncFunction('tools', 'console', code);
    const result = await fn(tools, consoleShim);
    send({ type: 'done', ok: true, result: result === undefined ? null : result, logs });
  } catch (error) {
    send({
      type: 'done',
      ok: false,
      error: (error && error.stack) ? String(error.stack) : String(error),
      logs,
    });
  }
})();
