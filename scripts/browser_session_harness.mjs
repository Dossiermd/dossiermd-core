/** Built-SPA HTTPS proxy. Private controls and credentials never share a public listener. */
import http from 'node:http';
import https from 'node:https';
import { spawn, execFileSync } from 'node:child_process';
import { createInterface } from 'node:readline';
import { createHash, randomBytes, timingSafeEqual } from 'node:crypto';
import { mkdtemp, readFile, rm, stat } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
export const profileFor = (value, loopback = false) => {
  if (value === 'release' && loopback) throw Error('Release acceptance requires the full HTTPS matrix');
  if (value === undefined || value === 'adapter') return 'adapter';
  if (value === 'release') return value;
  throw Error('DM_SESSION_E2E_PROFILE must be adapter or release');
};
export function assertSessionResults(results) {
  if (!results.length || results.some(r => r.status !== 'passed' || r.expectedStatus !== 'passed')) {
    throw Error('Session gate requires nonzero cases, all executed and passed');
  }
}
export function staticFile(directory, raw) {
  const decoded = decodeURIComponent(raw.split('?')[0]);
  if (decoded.includes('\0') || decoded.split('/').includes('..') || decoded.includes('\\')) throw Error('Invalid static path');
  const path = resolve(directory, '.' + decoded);
  if (path === resolve(directory)) return resolve(directory, 'index.html');
  if (!path.startsWith(resolve(directory) + sep)) throw Error('Invalid static path');
  return path;
}
export function sessionResourceReadRoute(method, rawPath) {
  if (method !== 'GET') return null;
  const path = rawPath.split('?')[0];
  if (path.includes('/auth/')) return null;
  // LoginPage's public demo_enabled probe sends no bearer and reads no patient record.
  if (path === '/instance-info') return null;
  // The start-up minimum-version read (ADR-0062) is public too: no bearer, no cookie, three
  // version strings.
  if (path === '/client-policy') return null;
  // Fixed templates only: URLs, identifiers and query values must never reach diagnostics.
  if (['/me', '/events', '/admin/users', '/admin/admins'].includes(path)) return path;
  if (/^\/families\/[0-9a-f-]{36}\/records$/.test(path)) return '/families/:family_id/records';
  return '/:other-resource';
}
export function failSessionRequest(res) {
  // A socket reset can be replayed by Chromium before fetch observes a failure.
  res.writeHead(502, { 'content-type': 'text/plain', 'cache-control': 'no-store' });
  res.end('Fixture upstream unavailable');
}
export function deliverHeldResponse(held, { dropBody = false, dropResponse = false } = {}) {
  if (held.reply.destroyed) return;
  if (dropResponse) { held.reply.destroy(); return; }
  held.reply.writeHead(held.status, held.headers);
  if (dropBody) { held.reply.flushHeaders(); setTimeout(() => held.reply.destroy(), 100); }
  else held.reply.end(Buffer.concat(held.parts));
}
export function buildSessionApps(run = execFileSync) {
  for (const app of ['web', 'admin']) run('npm', ['run', `build:${app}`], {
    cwd: root, stdio: 'inherit', env: {
      ...process.env, VITE_API_URL: '/api', VITE_BROWSER_CREDENTIALS: 'same-origin',
    },
  });
}
function listen(server, port) {
  return new Promise((yes, no) => { server.once('error', no); server.listen(port, '127.0.0.1', yes); });
}
/** The gate runs against a throwaway local stack, so a failure's real cause is always printed. */
const describe = error => error instanceof Error ? `${error.message}\n${error.stack ?? ''}` : String(error);
const json = (res, status, value) => { res.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store' }); res.end(JSON.stringify(value)); };
async function body(req) {
  let value = ''; for await (const part of req) { value += part; if (value.length > 65536) throw Error('Control body too large'); }
  return value ? JSON.parse(value) : {};
}
export async function startHarness() {
  profileFor(process.env.DM_SESSION_E2E_PROFILE, process.env.DM_SESSION_E2E_LOOPBACK === '1');
  for (const name of ['DM_TEST_DATABASE_URL', 'DM_TEST_REDIS_URL']) if (!process.env[name]) throw Error(`Missing ${name}`);
  if (process.env.DM_SESSION_E2E_DISPOSABLE !== '1') throw Error('Set DM_SESSION_E2E_DISPOSABLE=1 for scratch stores');
  // Playwright's global setup is also a supported entry, bypassing the runner script.
  // An existing dist can predate a fix; build both clients before opening any listener.
  buildSessionApps();
  for (const app of ['web', 'admin']) if (!existsSync(resolve(root, app, 'dist/index.html'))) throw Error(`Build ${app} first`);
  const loopback = process.env.DM_SESSION_E2E_LOOPBACK === '1';
  const temporary = await mkdtemp(resolve(tmpdir(), 'dossier-session-'));
  const capability = randomBytes(32).toString('hex');
  let child, next = 0, disposed = false, stopping;
  const listeners = [], replies = new Map(), holds = new Map();
  const signals = new Map();
  const counters = { migrationReservationCount: 0, legacyExchangeCount: 0, logoutCount: 0, sseOpenCount: 0, resourceReadCount: 0, instanceInfoReadCount: 0, demoIssueCount: 0 };
  const resourceReadsByRoute = {};
  const blockedCookies = new Set(), failedPaths = new Set(), exchangeIds = new Set();
  // Operation-ID digests of every refresh the API accepted, in order: a repeated digest is the
  // server acknowledging an already-committed rotation, a new one is a fresh rotation.
  const refreshOperations = [];
  const rpc = message => new Promise((yes, no) => {
    if (!child || child.exitCode !== null || child.stdio[3].destroyed) { no(Error("Scratch API is unavailable")); return; }
    const id = ++next;
    const timer = setTimeout(() => { replies.delete(id); no(Error('Private fixture timed out')); }, 20000);
    replies.set(id, { yes, no, timer });
    child.stdio[3].write(JSON.stringify({ id, ...message }) + '\n');
  });
  function stop() { return stopping ??= cleanup(); }
  async function cleanup() {
    disposed = true;
    for (const [signal, handler] of signals) process.removeListener(signal, handler);
    for (const held of holds.values()) { held.reply?.destroy(); held.upstream?.destroy(); }
    for (const server of listeners) { server.closeAllConnections(); await new Promise(r => server.close(r)); }
    if (child && child.exitCode === null) {
      // Dispose while the IPC reader is alive, before stopping uvicorn.
      try { await rpc({ action: 'dispose' }); } catch (error) { console.error(`Scratch API dispose failed (the scratch DB remains owner-disposable): ${describe(error)}`); }
      child.stdio[3].end();
      child.kill('SIGTERM');
      await Promise.race([new Promise(r => child.once('exit', r)), new Promise(r => setTimeout(r, 4000))]);
      if (child.exitCode === null) child.kill('SIGKILL');
    }
    for (const reply of replies.values()) { clearTimeout(reply.timer); reply.no(Error('Private fixture stopped')); }
    replies.clear();
    await rm(temporary, { recursive: true, force: true });
  }
  for (const [signal, status] of [['SIGINT', 130], ['SIGTERM', 143]]) {
    const handler = () => { void stop().finally(() => process.exit(status)); };
    signals.set(signal, handler); process.once(signal, handler);
  }
  try {
    execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=dossiermd.test', '-addext', 'subjectAltName=DNS:app.eu.dossiermd.test,DNS:admin.eu.dossiermd.test,DNS:api.eu.dossiermd.test', '-keyout', resolve(temporary, 'key.pem'), '-out', resolve(temporary, 'cert.pem')], { stdio: 'ignore' });
    const tls = { key: await readFile(resolve(temporary, 'key.pem')), cert: await readFile(resolve(temporary, 'cert.pem')) };
    const python = process.env.DM_SESSION_E2E_PYTHON ?? 'python3';
    let readyResolve, readyReject;
    const startup = new Promise((yes, no) => { readyResolve = yes; readyReject = no; });
    child = spawn(python, ['-m', 'tests.browser_session_app'], {
      cwd: root, env: { ...process.env, PYTHONPATH: root, PYTHONDONTWRITEBYTECODE: '1' }, stdio: ['ignore', 'inherit', 'inherit', 'pipe', 'pipe'],
    });
    child.once('error', error => { const failure = Error(`Cannot start scratch API: ${error.message}`); readyReject(failure); for (const reply of replies.values()) reply.no(failure); });
    child.stdio[3].on('error', () => {});
    createInterface({ input: child.stdio[4] }).on('line', line => {
      const message = JSON.parse(line); if (message.ready) { readyResolve(); return; } const reply = replies.get(message.id); if (!reply) return;
      clearTimeout(reply.timer); replies.delete(message.id);
      if (message.error) reply.no(Error(message.error)); else reply.yes(message.result);
    });
    child.once('exit', (code, signal) => { readyReject(Error(`Scratch API exited (code ${code}, signal ${signal}); verify migrated disposable stores and free port 7440`)); if (!disposed) void stop(); });
    const startupTimer = setTimeout(() => readyReject(Error('Scratch API startup timed out')), 30000);
    try { await startup; } finally { clearTimeout(startupTimer); }
    const endpoints = loopback ? [['user', 7444, 'localhost:7444', 'web'], ['admin', 7445, 'localhost:7445', 'admin']] : [['user', 7441, 'app.eu.dossiermd.test:7441', 'web'], ['admin', 7442, 'admin.eu.dossiermd.test:7442', 'admin'], ['api', 7446, 'api.eu.dossiermd.test:7446', 'api']];
    for (const [realm, port, host, app] of endpoints) {
      const handle = async (req, res) => {
        if (req.headers.host !== host) { res.writeHead(421); res.end(); return; }
        try {
          if (req.url === '/__session_fixture') { res.writeHead(200, { 'content-type': 'text/html', 'cache-control': 'no-store' }); res.end('<!doctype html><title>Session fixture</title>'); return; }
          if (app !== 'api' && !req.url.startsWith('/api/')) {
            const directory = resolve(root, app, 'dist'); let path = staticFile(directory, req.url);
            if (!existsSync(path) || !(await stat(path)).isFile()) path = resolve(directory, 'index.html');
            const mime = path.endsWith('.js') ? 'application/javascript' : path.endsWith('.css') ? 'text/css' : path.endsWith('.html') ? 'text/html' : path.endsWith('.woff2') ? 'font/woff2' : 'application/octet-stream';
            res.writeHead(200, { 'content-type': mime, 'cache-control': 'no-cache' }); res.end(await readFile(path)); return;
          }
          const apiPath = app === 'api' ? req.url : req.url.slice(4);
          const path = apiPath.split('?')[0];
          if (path === '/auth/demo-session') counters.demoIssueCount++;
          if (path === '/events') counters.sseOpenCount++;
          if (path === '/instance-info' && req.method === 'GET') counters.instanceInfoReadCount++;
          const readRoute = sessionResourceReadRoute(req.method, apiPath);
          if (readRoute) {
            counters.resourceReadCount++;
            resourceReadsByRoute[readRoute] = (resourceReadsByRoute[readRoute] ?? 0) + 1;
          }
          let requestBody = ''; const chunks = [];
          for await (const chunk of req) { chunks.push(chunk); if (requestBody.length < 65536) requestBody += chunk.toString(); }
          if (path.endsWith('/legacy-exchange')) exchangeIds.add(createHash('sha256').update(JSON.parse(requestBody).request_id ?? '').digest('hex'));
          if (failedPaths.delete(path)) { failSessionRequest(res); return; }
          const held = [...holds.values()].find(h => !h.claimed && (h.path === path || h.path === '/admin/admins/:self' && /^\/admin\/admins\/[0-9a-f-]{36}$/.test(path)));
          if (held) { held.claimed = true; held.reply = res; }
          const dispatch = () => {
          const upstream = http.request({ host: '127.0.0.1', port: 7440, path: apiPath, method: req.method, headers: { ...req.headers, ...(blockedCookies.has(realm) ? { cookie: '' } : {}), host } }, response => {
            if (response.statusCode >= 200 && response.statusCode < 300) {
              if (path.endsWith('/browser-context') && JSON.parse(requestBody || '{}').action === 'begin_signin') counters.migrationReservationCount++;
              if (path.endsWith('/legacy-exchange')) counters.legacyExchangeCount++;
              if (path.endsWith('/logout')) counters.logoutCount++;
              if (path.endsWith('/auth/refresh')) refreshOperations.push(createHash('sha256').update(JSON.parse(requestBody || '{}').request_id ?? '').digest('hex'));
            }
            if (blockedCookies.has(realm)) delete response.headers['set-cookie'];
            // A page that closes its live-update stream ends it on the API too.
            if (!held) { res.on('close', () => response.destroy()); res.writeHead(response.statusCode, response.headers); response.pipe(res); return; }
            held.status = response.statusCode; held.headers = response.headers; held.parts = [];
            response.on('data', chunk => held.parts.push(chunk));
            response.on('end', () => { held.committed = true; });
          });
          if (held) held.upstream = upstream;
          upstream.on('error', error => { console.error(`Proxy upstream error for ${req.method} ${path}: ${describe(error)}`); if (!res.headersSent) res.writeHead(502); res.end(); });
          for (const chunk of chunks) upstream.write(chunk); upstream.end();
          };
          if (held?.before) { held.dispatch = dispatch; held.received = true; } else dispatch();
        } catch (error) { console.error(`Proxy request failed for ${req.method} ${req.url}: ${describe(error)}`); if (!res.headersSent) res.writeHead(400); res.end(); }
      };
      const server = loopback ? http.createServer(handle) : https.createServer(tls, handle);
      await listen(server, port); listeners.push(server);
    }
    const control = http.createServer(async (req, res) => {
      const presented = Buffer.from(req.headers.authorization ?? ''); const expected = Buffer.from('Bearer ' + capability);
      if (presented.length !== expected.length || !timingSafeEqual(presented, expected) || req.method !== 'POST' || req.url !== '/') { json(res, 403, {}); return; }
      try {
        const message = await body(req);
        if (message.action === 'hold') {
          if (!/^\/(?:admin\/)?auth\/(?:refresh|logout|legacy-exchange|change-password|login|2fa\/verify|passkeys\/login\/complete)$/.test(message.path) && !['/me', '/admin/auth/me', '/events/ticket', '/admin/users', '/admin/admins/:self'].includes(message.path) && !/^\/families\/[0-9a-f-]{36}\/records$/.test(message.path) && !/^\/admin\/users\/[0-9a-f-]{36}$/.test(message.path)) throw Error('Unreviewed hold target');
          const id = ++next; holds.set(id, { path: message.path, committed: false, before: message.before === true }); json(res, 200, { id });
        } else if (message.action === 'held') {
          const held = holds.get(message.id);
          json(res, 200, { committed: held?.committed === true, received: held?.received === true, status: held?.status ?? 0, setCookieCount: held?.headers?.['set-cookie']?.length ?? 0 });
        } else if (message.action === 'dispatch') {
          const h = holds.get(message.id); if (!h?.dispatch) throw Error('Request not received');
          h.dispatch(); h.dispatch = undefined; json(res, 200, {});
        } else if (message.action === 'release') {
          const h = holds.get(message.id); if (!h?.committed) throw Error('Response not committed');
          deliverHeldResponse(h, message);
          holds.delete(message.id); json(res, 200, {});
        } else if (message.action === 'failNext') {
          if (!['/auth/legacy-exchange', '/auth/refresh', '/admin/auth/refresh'].includes(message.path)) throw Error('Invalid fault target');
          failedPaths.add(message.path); json(res, 200, {});
        } else if (message.action === 'cookies') {
          if (!['user', 'admin'].includes(message.realm)) throw Error('Invalid realm');
          if (message.blocked) blockedCookies.add(message.realm); else blockedCookies.delete(message.realm);
          json(res, 200, {});
        } else if (message.action === 'state') {
          const state = await rpc(message); json(res, 200, { ...state, ...counters, resourceReadsByRoute, rotationCount: state.rotationCount, distinctExchangeOperationCount: exchangeIds.size, refreshOperations: [...refreshOperations] });
        } else if (message.action === 'dispose') {
          for (const h of holds.values()) { h.reply?.destroy(); h.upstream?.destroy(); } holds.clear(); blockedCookies.clear(); failedPaths.clear(); exchangeIds.clear(); refreshOperations.length = 0;
          const result = await rpc(message); for (const key of Object.keys(counters)) counters[key] = 0;
          for (const key of Object.keys(resourceReadsByRoute)) delete resourceReadsByRoute[key];
          json(res, 200, result);
        } else if (['seed', 'advance', 'enableDemoEntrance'].includes(message.action)) json(res, 200, await rpc(message));
        else json(res, 400, {});
      } catch (error) { console.error(`Private fixture control failed: ${describe(error)}`); json(res, 500, { error: `Private fixture control failed: ${describe(error)}` }); }
    });
    await listen(control, 7443); listeners.push(control);
    process.env.DM_SESSION_CONTROL_CAPABILITY = capability;
    return { stop };
  } catch (error) { await stop(); throw error; }
}
