import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createRequire } from 'node:module';
import { spawnSync } from 'node:child_process';
import { dirname, resolve } from 'node:path';
import vm from 'node:vm';
import { assertSessionResults, staticFile, profileFor, failSessionRequest, deliverHeldResponse, buildSessionApps, sessionResourceReadRoute } from './browser_session_harness.mjs';

test('public demo availability is bootstrap, while signed-out resource attempts still count', () => {
  assert.equal(sessionResourceReadRoute('GET', '/instance-info'), null);
  assert.equal(sessionResourceReadRoute('GET', '/instance-info?ignored=fixture'), null);
  assert.equal(sessionResourceReadRoute('GET', '/client-policy'), null);
  assert.equal(sessionResourceReadRoute('GET', '/client-policy/private'), '/:other-resource');
  assert.equal(sessionResourceReadRoute('GET', '/auth/browser-context'), null);
  assert.equal(sessionResourceReadRoute('POST', '/auth/refresh'), null);
  for (const path of ['/me', '/events', '/admin/users']) {
    assert.equal(sessionResourceReadRoute('GET', path), path);
  }
  assert.equal(sessionResourceReadRoute('GET', '/families/11111111-1111-4111-8111-111111111111/records'), '/families/:family_id/records');
  // No broad "public" exemption: newly added and unknown GETs fail closed as resources.
  for (const path of ['/instance-info/private', '/demo/data', '/unknown']) {
    assert.equal(sessionResourceReadRoute('GET', path), '/:other-resource');
  }
});

test('resource diagnostics retain only reviewed templates, never path values or queries', () => {
  for (const path of ['/me?email=private', '/events?token=private', '/admin/users?search=private',
    '/families/11111111-1111-4111-8111-111111111111/records?title=private',
    '/families/private/records', '/shared/private', '/unknown/private?token=private']) {
    const route = sessionResourceReadRoute('GET', path);
    assert.ok(['/me', '/events', '/admin/users', '/families/:family_id/records', '/:other-resource'].includes(route));
    assert.equal(route.includes('private'), false);
    assert.equal(route.includes('?'), false);
  }
});

test('client builds use current patient and operator sources with the reviewed transport', () => {
  const calls = [];
  buildSessionApps((command, args, options) => { calls.push({ command, args, options }); });
  assert.deepEqual(calls.map(({ command, args }) => [command, args]), [
    ['npm', ['run', 'build:web']], ['npm', ['run', 'build:admin']],
  ]);
  for (const { options } of calls) {
    assert.equal(options.cwd, resolve(import.meta.dirname, '..'));
    assert.equal(options.env.VITE_API_URL, '/api');
    assert.equal(options.env.VITE_BROWSER_CREDENTIALS, 'same-origin');
    assert.equal(options.stdio, 'inherit');
  }
});

test('a failed client build stops setup instead of serving an older successful build', () => {
  for (const failing of ['build:web', 'build:admin']) {
    const attempted = [];
    assert.throws(() => buildSessionApps((_command, args) => {
      attempted.push(args[1]);
      if (args[1] === failing) throw Error('Build failed');
    }), { message: 'Build failed' });
    assert.deepEqual(attempted, failing === 'build:web' ? ['build:web'] : ['build:web', 'build:admin']);
  }
});

test('pinned Playwright loads the session reporter and setup before scratch-store validation', () => {
  // Native Node imports alone miss Playwright's CommonJS transform of ESM dependencies.
  for (const [profile, loopback] of [['adapter', '0'], ['adapter', '1'], ['release', '0']]) {
    const child = spawnSync(process.execPath, ['--input-type=module', '--eval', `
      import assert from 'node:assert/strict';
      import { resolve } from 'node:path';
      import playwright from './viewer/node_modules/playwright/lib/common/index.js';
      const { requireOrImport } = playwright.transform;
      const { default: Reporter } = await requireOrImport(resolve('web/e2e/sessions-reporter.ts'));
      assert.equal(typeof new Reporter().onTestEnd, 'function');
      const { default: setup } = await requireOrImport(resolve('web/e2e/sessions-setup.ts'));
      await assert.rejects(setup, { message: 'Missing DM_TEST_DATABASE_URL' });
    `], { cwd: resolve(import.meta.dirname, '..'), env: {
      ...process.env, DM_SESSION_E2E_PROFILE: profile, DM_SESSION_E2E_LOOPBACK: loopback,
      DM_TEST_DATABASE_URL: '', DM_TEST_REDIS_URL: '', DM_SESSION_E2E_DISPOSABLE: '',
    }, stdio: 'inherit', timeout: 30000 });
    assert.ifError(child.error);
    assert.equal(child.status, 0, `${profile}/${loopback}: Playwright module loading failed`);
  }
});

test('zero, skipped, failed or truncated release suites cannot attest success', () => {
  assert.throws(() => assertSessionResults([]));
  for (const status of ['skipped', 'failed', 'timedOut', 'interrupted']) {
    assert.throws(() => assertSessionResults([{ status, expectedStatus: 'passed' }]));
  }
  assertSessionResults([{ status: 'passed', expectedStatus: 'passed' }]);
  assert.throws(() => assertSessionResults([{ status: 'passed', expectedStatus: 'skipped' }]));
});
test('profiles are explicit and closed', () => {
  assert.equal(profileFor(undefined), 'adapter');
  assert.equal(profileFor('release'), 'release');
  assert.throws(() => profileFor('typo'));
});
test('static serving confines files to built assets and never exposes source/control files', () => {
  assert.equal(staticFile('/tmp/dist', '/assets/app.js'), '/tmp/dist/assets/app.js');
  // The document root is the SPA shell, not an invalid path: every case that opens a tab loads "/".
  assert.equal(staticFile('/tmp/dist', '/'), '/tmp/dist/index.html');
  assert.equal(staticFile('/tmp/dist', '/?next=%2Fhome'), '/tmp/dist/index.html');
  for (const path of ['/../secret', '/%2e%2e/secret', '/assets/../../secret', '/%00']) {
    assert.throws(() => staticFile('/tmp/dist', path));
  }
});

import { demoEntranceBuilt, requiredSessionTitles, sessionSelectionIsComplete } from '../web/e2e/session-matrix.ts';
test('both full profiles and loopback require every reviewed title exactly once', () => {
  for (const demo of [false, true]) {
    for (const [profile, loopback] of [['adapter', false], ['adapter', true], ['release', false]]) {
      const titles = requiredSessionTitles(profile, loopback, demo);
      assert.equal(sessionSelectionIsComplete(titles, profile, loopback, demo), true);
      for (const incomplete of [[], titles.slice(1), [...titles, titles[0]]]) {
        assert.equal(sessionSelectionIsComplete(incomplete, profile, loopback, demo), false);
      }
    }
    assert.equal(sessionSelectionIsComplete(requiredSessionTitles('adapter', false, demo), 'release', false, demo), false);
  }
});

test('demo cases are required only when a client extension provides the demo entrance', () => {
  assert.equal(demoEntranceBuilt({}), false);
  assert.equal(demoEntranceBuilt({ DM_CLIENT_EXTENSION: ' ' }), false);
  assert.equal(demoEntranceBuilt({ DM_CLIENT_EXTENSION: 'ext', DM_EDITION: 'community' }), false);
  assert.equal(demoEntranceBuilt({ DM_CLIENT_EXTENSION: 'ext' }), true);
  const isDemo = title => title.includes(' demo ');
  for (const profile of ['adapter', 'release']) {
    assert.equal(requiredSessionTitles(profile, false, false).some(isDemo), false);
    assert.equal(requiredSessionTitles(profile, false, true).filter(isDemo).length, profile === 'release' ? 4 : 2);
  }
});

import { fixtureTotp } from '../web/e2e/fixture-totp.mjs';
test('candidate fixture codes use RFC 6238 at the controlled clock', () => {
  assert.equal(fixtureTotp('GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ', 59000), '287082');
  assert.throws(() => fixtureTotp('not a base32 fixture', 0));
});

test('loopback smoke can never substitute for candidate release acceptance', () => {
  assert.throws(() => profileFor('release', true));
  assert.throws(() => requiredSessionTitles('release', true));
});

test('actual suite collection includes every adapter and release case at collection time', () => {
  const require = createRequire(import.meta.url);
  const ts = require('../web/node_modules/typescript');
  for (const [profile, loopback, extension] of [['adapter', false], ['adapter', true], ['release', false], ['adapter', false, 'ext'], ['release', false, 'ext']]) {
    const titles = [];
    const cache = new Map();
    function load(filename) {
      if (cache.has(filename)) return cache.get(filename).exports;
      const module = { exports: {} };
      cache.set(filename, module);
      const code = ts.transpileModule(readFileSync(filename, 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
      }).outputText;
      const scopedRequire = specifier => {
        if (specifier.endsWith('session-playwright')) return { test: title => titles.push(title) };
        if (specifier.endsWith('session-helpers')) return {};
        if (specifier.startsWith('.') && !specifier.endsWith('.mjs')) return load(resolve(dirname(filename), specifier + '.ts'));
        return createRequire(filename)(specifier);
      };
      vm.runInNewContext(code, { require: scopedRequire, module, exports: module.exports,
        process: { env: { DM_SESSION_E2E_PROFILE: profile, DM_SESSION_E2E_LOOPBACK: loopback ? '1' : undefined, DM_CLIENT_EXTENSION: extension } },
      }, { filename });
      return module.exports;
    }
    for (const file of loopback ? ['session-loopback'] : ['session-boundaries', 'operator-session']) {
      load(resolve('web/e2e/tests/' + file + '.spec.ts'));
    }
    assert.deepEqual([...titles].sort(), requiredSessionTitles(profile, loopback, Boolean(extension)).sort());
  }
});

test('the default Playwright command collects only the ordinary running-stack journeys', () => {
  // Resolve the ordinary package's absent dependency to the installed viewer runtime
  // for discovery only. No installs, setup or browser; execute the actual default config.
  const directory = mkdtempSync('/tmp/dossier-session-collection-');
  try {
    const output = resolve(directory, 'collection.json');
    const runtime = new URL('../viewer/node_modules/@playwright/test/index.mjs', import.meta.url).href;
    const hook = `import { registerHooks } from 'node:module'; registerHooks({
      resolve(name, context, next) { return next(name === '@playwright/test' ? ${JSON.stringify(runtime)} : name, context); }
    });`;
    const child = spawnSync(process.execPath, ['--import', 'data:text/javascript,' + encodeURIComponent(hook),
      resolve('viewer/node_modules/playwright/cli.js'), 'test',
      '--config', 'web/e2e/playwright.config.ts', '--list', '--reporter=json'], {
      cwd: resolve(import.meta.dirname, '..'), stdio: 'inherit', timeout: 30000,
      env: { ...process.env, PLAYWRIGHT_JSON_OUTPUT_FILE: output },
    });
    assert.ifError(child.error);
    assert.equal(child.status, 0, 'Default collection must not load the private session runtime or harness');
    const report = JSON.parse(readFileSync(output, 'utf8'));
    assert.deepEqual(report.errors, []);
    // Reviewed list. The config's testDir is the e2e root (so the clinical spec is found), hence
    // the tests/ prefix. A new ordinary journey is added here; a session suite never is.
    assert.deepEqual(report.suites.map(suite => suite.file).sort(), [
      'clinical-correctness.spec.ts',
      'tests/accessibility-appearance.spec.ts', 'tests/ci-admission-reset.spec.ts',
      'tests/create-form-retry.spec.ts', 'tests/doctor-sharing.spec.ts',
      'tests/empty-state.spec.ts', 'tests/family-history-context.spec.ts', 'tests/feature-flag-deep-link.spec.ts',
      'tests/file-safety.spec.ts', 'tests/measurement-back-entry.spec.ts', 'tests/measurements.spec.ts',
      'tests/quick-add-dose.spec.ts', 'tests/quick-add-reading.spec.ts',
      'tests/recent-auth-egress.spec.ts', 'tests/regimen-presentation.spec.ts',
      'tests/regimen-search-private.spec.ts', 'tests/schedule.spec.ts',
      'tests/settings-navigation.spec.ts', 'tests/shared-consumers.spec.ts',
      'tests/signin-link-bootstrap.spec.ts', 'tests/your-data-plan.spec.ts',
    ]);
  } finally { rmSync(directory, { recursive: true, force: true }); }
});

test('the independent-demo release case sends its denied write through the loopback helper', async () => {
  const require = createRequire(import.meta.url);
  const ts = require('../web/node_modules/typescript');
  const cases = new Map();
  const probes = [];
  const visitors = [];
  const browserExpect = value => ({
    toBe: expected => assert.equal(value, expected),
    toBeVisible: async () => assert.ok(value),
  });
  function visitor() {
    const page = {
      goto: async () => {}, reload: async () => {},
      waitForResponse: async () => ({ status: () => 200, json: async () => ({ transport: 'browser' }) }),
      waitForRequest: async predicate => {
        const request = { url: () => 'https://app.eu.dossiermd.test:7441/api/me',
          headers: () => ({ authorization: 'Bearer fictional-demo-access' }) };
        assert.equal(!!predicate(request), true);
        return request;
      },
      getByRole: () => ({ click: async () => {} }), getByText: () => ({}),
    };
    const c = {
      origin: 'https://app.eu.dossiermd.test:7441', pages: [page], newPage: async () => page,
      context: { request: { post: () => assert.fail('Virtual-host requests bypass loopback DNS') } },
      assertPrivateCookies: async () => {}, persistentCredentialCount: async () => 0,
      refusalStatus: async (path, options) => { probes.push({ c, path, options }); return 403; },
      dispose: async () => {},
    };
    visitors.push(c);
    return c;
  }
  const module = { exports: {} };
  const code = ts.transpileModule(readFileSync('web/e2e/tests/session-release.cases.ts', 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  vm.runInNewContext(code, { module, exports: module.exports, process: { env: {} },
    require: name => {
      if (name === '../session-playwright') return { test: (title, run) => cases.set(title, run), expect: browserExpect };
      if (name === './session-helpers') return { sessionCase: async () => visitor(), withCleanup: async (body, ...cleanups) => { await body(); for (const cleanup of cleanups) await cleanup(); } };
      if (name === '../fixture-totp.mjs') return { fixtureTotp };
      if (name === '../session-matrix') return { demoEntranceBuilt: () => true };
      return require(name);
    },
  });
  module.exports.registerReleaseCases('user');
  const run = cases.get('[release] patient: independent demo visitors remain read-only when the other signs out');
  assert.equal(typeof run, 'function');
  await run({ browser: {} });
  assert.equal(probes.length, 1);
  assert.equal(probes[0].c, visitors[1]);
  assert.equal(probes[0].path, '/units');
  assert.equal(probes[0].options.method, 'POST');
  assert.equal(probes[0].options.headers.Authorization, 'Bearer fictional-demo-access');
  assert.equal(probes[0].options.data.name, 'fictional denied write');
});

async function sessionAuditFixture({ local = {}, session = {}, indexed = [], cookie = '', elapsedMs = 0, profile = 'adapter', requestError = false } = {}) {
  const require = createRequire(import.meta.url);
  const ts = require('../web/node_modules/typescript');
  const module = { exports: {} };
  const code = ts.transpileModule(readFileSync('web/e2e/tests/session-helpers.ts', 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  vm.runInNewContext(code, { module, exports: module.exports, URL, process: { env: { DM_SESSION_E2E_PROFILE: profile } },
    fetch: async () => ({ ok: true, json: async () => ({ elapsedMs }) }),
    require: name => {
      assert.equal(name, '../session-playwright');
      return { expect: value => ({ toBe: expected => assert.equal(value, expected) }) };
    },
  });
  const storage = values => ({ length: Object.keys(values).length,
    key: i => Object.keys(values)[i], getItem: key => values[key] ?? null });
  // Only the browser I/O is substituted: the installed audit/evaluation code runs as-is.
  const pageWorld = vm.createContext({ window: {}, document: { cookie },
    localStorage: storage(local), sessionStorage: storage(session),
    BroadcastChannel: class { constructor(name) { this.name = name; } postMessage() {} },
    indexedDB: {
      databases: async () => [{ name: 'fictional-vault' }],
      open() {
        const request = {};
        queueMicrotask(() => { request.result = {
          objectStoreNames: ['entries'], close() {},
          transaction: () => ({ objectStore: () => ({ openCursor() {
            const cursorRequest = {}; let index = 0;
            const next = () => queueMicrotask(() => {
              cursorRequest.result = index < indexed.length
                ? { key: index, value: indexed[index++], continue: next } : null;
              cursorRequest.onsuccess();
            });
            next(); return cursorRequest;
          } }) }),
        }; request.onsuccess(); });
        return request;
      },
    },
  });
  const page = { isClosed: () => false,
    evaluate: fn => vm.runInContext(`(${fn.toString()})()`, pageWorld) };
  const requests = [];
  const c = await module.exports.sessionCase({ newContext: async () => ({
    addInitScript: async fn => page.evaluate(fn), route: async () => {},
    cookies: async () => [{ name: '__Host-dossier-refresh', value: 'synthetic-cookie' }],
    request: { fetch: async (url, options) => {
      requests.push({ url, options });
      if (requestError) throw new Error('synthetic request failure');
      return { status: () => 403 };
    } },
  }) }, { realm: 'user', profile });
  c.pages.push(page);
  return { c, requests, post: (message, channel = 'dossiermd-auth-v1') => {
    pageWorld.message = message;
    pageWorld.channel = channel;
    vm.runInContext('new BroadcastChannel(channel).postMessage(message)', pageWorld);
  } };
}

test('session helper accepts in-memory access broadcasts and rejects every extra field', async () => {
  const base = { version: 1, realm: 'user', event_id: 'A'.repeat(43), boundary_nonce: null };
  const context_id = '00000000-0000-4000-8000-000000000001';
  const session_id = '00000000-0000-4000-8000-000000000002';
  const refresh = { ...base, kind: 'refresh', context_id, epoch: 1, session: {
    transport: 'browser', token_type: 'bearer', access_token: 'eyJfictional.payload.signature',
    session_id, refresh_generation: 0, session_expires_at: '2099-01-02T00:00:00Z',
    idle_expires_at: '2099-01-01T00:00:00Z',
  } };
  const good = await sessionAuditFixture();
  for (const message of [refresh, { ...base, kind: 'boundary' },
    { ...base, kind: 'sync', context_id, epoch: 1, session_id, generation: 0 }]) good.post(message);
  good.post({ ...refresh, realm: 'admin' }, 'dossiermd-admin-auth-v1');
  assert.equal(await good.c.persistentCredentialCount(), 0);
  for (const message of [
    { ...refresh, profile: {} }, { ...refresh, arbitrary: true },
    { ...base, kind: 'boundary', profile: {} },
    { ...base, kind: 'sync', context_id, epoch: 1, session_id, generation: 0, arbitrary: true },
    ...['refresh_token', 'recovery_code', 'email', 'display_name', 'arbitrary']
      .map(key => ({ ...refresh, session: { ...refresh.session, [key]: 'fictional' } })),
    { ...refresh, epoch: '1' }, { ...refresh, event_id: 'invalid' },
    { ...refresh, realm: 'admin' },
    { ...refresh, session: { ...refresh.session, transport: 'native' } },
  ]) {
    const bad = await sessionAuditFixture(); bad.post(message);
    await assert.rejects(() => bad.c.persistentCredentialCount());
  }
});

test('session helper scans IndexedDB, JS cookies and both persistent stores strictly', async () => {
  for (const retained of [
    { indexed: [{ nested: { access_token: 'fictional-access' } }] },
    { cookie: 'access_token=eyJfictional.payload.signature' },
    { cookie: 'session=%7B%22refresh_token%22%3A%22fictional%22%7D' },
    { local: { session: JSON.stringify({ access_token: 'fictional-access' }) } },
    { session: { session: JSON.stringify({ refresh_token: 'dmr1.fictional' }) } },
  ]) {
    const { c } = await sessionAuditFixture(retained);
    assert.equal(await c.persistentCredentialCount(), 1);
  }
});

test('a new release case starts at the monotonic server clock', async () => {
  const { c } = await sessionAuditFixture({ elapsedMs: 62000, profile: 'release' });
  assert.equal(c.now(), Date.parse('2026-10-18T12:00:00Z') + 62000);
});

test('refusal probes use loopback DNS while preserving the exact Host, Origin and browser cookies', async () => {
  const { c, requests } = await sessionAuditFixture();
  assert.equal(await c.refusalStatus('/auth/refresh', { method: 'POST', headers: { Origin: 'null' }, data: { request_id: 'A'.repeat(43) } }), 403);
  assert.equal(new URL(requests[0].url).hostname, '127.0.0.1');
  assert.equal(requests[0].options.headers.Host, 'app.eu.dossiermd.test:7441');
  assert.equal(requests[0].options.headers.Origin, 'null');
  assert.equal(requests[0].options.headers.Cookie, '__Host-dossier-refresh=synthetic-cookie');
  await c.refusalStatus('/me');
  assert.equal(Object.hasOwn(requests[1].options.headers, 'Origin'), false);
});

test('a refusal probe failure surfaces the real request error', async () => {
  const { c } = await sessionAuditFixture({ requestError: true });
  await assert.rejects(() => c.refusalStatus('/me'), { message: 'Session refusal probe could not reach the local proxy: synthetic request failure' });
});

test('a failed request is a stable non-JSON proxy failure, never a replayable socket reset', () => {
  let status, headers, body;
  failSessionRequest({ writeHead(code, values) { status = code; headers = values; }, end(value) { body = value; },
    destroy() { assert.fail('socket resets allow Chromium to transparently retry'); } });
  assert.equal(status, 502);
  assert.equal(headers['content-type'], 'text/plain');
  assert.equal(headers['cache-control'], 'no-store');
  assert.equal(typeof body, 'string');
});

test('a first-cookie crash explicitly discards held headers and body', () => {
  let destroyed = false;
  deliverHeldResponse({ reply: { destroyed: false, destroy() { destroyed = true; },
    writeHead() { assert.fail('crashed first-cookie exchange must not deliver Set-Cookie'); },
    end() { assert.fail('crashed exchange must not deliver a body'); } } }, { dropResponse: true });
  assert.equal(destroyed, true);
});
