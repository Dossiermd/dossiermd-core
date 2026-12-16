/** Entry point: existing locks/dependencies/Chromium, explicit migrated scratch stores. */
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { profileFor } from './browser_session_harness.mjs';
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
profileFor(process.env.DM_SESSION_E2E_PROFILE, process.env.DM_SESSION_E2E_LOOPBACK === '1');
for (const name of ['DM_TEST_DATABASE_URL', 'DM_TEST_REDIS_URL']) if (!process.env[name]) throw Error(`Missing ${name}`);
if (process.env.DM_SESSION_E2E_DISPOSABLE !== '1') throw Error('Set DM_SESSION_E2E_DISPOSABLE=1');
if (process.argv.length !== 2) throw Error('Partial selection is forbidden for the session gate');
function run(command, args) {
  const child = spawnSync(command, args, { cwd: root, env: {
    ...process.env, VITE_API_URL: '/api', VITE_BROWSER_CREDENTIALS: 'same-origin',
  }, stdio: 'inherit' });
  if (child.error) console.error(`Failed to run ${command}: ${child.error.stack ?? child.error.message}`);
  if (child.error || child.status !== 0) process.exit(child.status ?? 1);
}
run(process.execPath, ['viewer/node_modules/@playwright/test/cli.js', 'test', '--config=web/e2e/playwright.sessions.config.ts']);
