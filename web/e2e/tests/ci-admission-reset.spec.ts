import { test, expect, type APIRequestContext } from "@playwright/test";
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { ADMISSION_RESET, PORTABILITY_ADMISSION_RESET, registerFreshUser } from "./helpers";

// The CI-only Redis admission reset accepts only this run's disposable
// Compose project, and a failed reset aborts setup. No browser, Docker daemon or API needed.
test("CI admission setup rejects unsafe projects and failed Redis reset", async () => {
  const project = process.env.E2E_BROWSER_PROJECT;
  const path = process.env.PATH;
  const bin = mkdtempSync(join(tmpdir(), "e2e-admission-"));
  try {
    process.env.E2E_BROWSER_PROJECT = "shared-production";
    await expect(registerFreshUser({} as APIRequestContext))
      .rejects.toThrow("Invalid disposable E2E project");
    writeFileSync(join(bin, "docker"), `#!/bin/sh\nprintf '%s\\n' "$@" > "${join(bin, "args")}"\nexit 71\n`, { mode: 0o700 });
    process.env.PATH = `${bin}:${path ?? ""}`;
    process.env.E2E_BROWSER_PROJECT = "browser-gate-0-1";
    await expect(registerFreshUser({} as APIRequestContext))
      .rejects.toMatchObject({ status: 71 });
    // Only this project's sign-up and patient browser-admission network buckets: never every limiter.
    const args = readFileSync(join(bin, "args"), "utf8").split("\n");
    expect(args.slice(0, 3)).toEqual(["compose", "-p", "browser-gate-0-1"]);
    expect(args.at(-2)).toBe(ADMISSION_RESET);
    expect(ADMISSION_RESET).toBe('for p in "auth:v1:network:register:*" "rl:browser:user:network:*"; do redis-cli --scan --pattern "$p" | xargs -r redis-cli del >/dev/null; done');
  } finally {
    if (project === undefined) delete process.env.E2E_BROWSER_PROJECT;
    else process.env.E2E_BROWSER_PROJECT = project;
    if (path === undefined) delete process.env.PATH;
    else process.env.PATH = path;
    rmSync(bin, { recursive: true, force: true });
  }
});

// The sharing-portability gate's stack is the job's Redis service container (db 15), not Compose.
test("portability admission reset accepts only a container id and targets db 15", async () => {
  const container = process.env.E2E_PORTABILITY_REDIS_CONTAINER;
  const path = process.env.PATH;
  const bin = mkdtempSync(join(tmpdir(), "s08-admission-"));
  try {
    process.env.E2E_PORTABILITY_REDIS_CONTAINER = "redis; rm -rf /";
    await expect(registerFreshUser({} as APIRequestContext))
      .rejects.toThrow("Invalid disposable Redis container");
    writeFileSync(join(bin, "docker"), `#!/bin/sh\nprintf '%s\\n' "$@" > "${join(bin, "args")}"\nexit 71\n`, { mode: 0o700 });
    process.env.PATH = `${bin}:${path ?? ""}`;
    process.env.E2E_PORTABILITY_REDIS_CONTAINER = "0123456789abcdef";
    await expect(registerFreshUser({} as APIRequestContext))
      .rejects.toMatchObject({ status: 71 });
    const args = readFileSync(join(bin, "args"), "utf8").split("\n");
    expect(args.slice(0, 4)).toEqual(["exec", "0123456789abcdef", "sh", "-ec"]);
    expect(args.at(-2)).toBe(PORTABILITY_ADMISSION_RESET);
    expect(PORTABILITY_ADMISSION_RESET).toBe('for p in "auth:v1:network:register:*" "rl:browser:user:network:*"; do redis-cli -n 15 --scan --pattern "$p" | xargs -r redis-cli -n 15 del >/dev/null; done');
  } finally {
    if (container === undefined) delete process.env.E2E_PORTABILITY_REDIS_CONTAINER;
    else process.env.E2E_PORTABILITY_REDIS_CONTAINER = container;
    if (path === undefined) delete process.env.PATH;
    else process.env.PATH = path;
    rmSync(bin, { recursive: true, force: true });
  }
});
    }
    process.env.PATH = `${bin}:${path ?? ""}`;
    process.env.E2E_PORTABILITY_REDIS_LOCAL = "1";
    // The hosted-only container id is empty on the self-hosted runner, and is never used there.
    process.env.E2E_PORTABILITY_REDIS_CONTAINER = "";
    await expect(registerFreshUser({} as APIRequestContext))
      .rejects.toMatchObject({ status: 71 });
    const args = readFileSync(join(bin, "args"), "utf8").split("\n");
    expect(args.slice(0, 2)).toEqual(["sh", "-ec"]);
    expect(args.at(-2)).toBe(PORTABILITY_ADMISSION_RESET);
    expect(args).toHaveLength(4);
  } finally {
    if (local === undefined) delete process.env.E2E_PORTABILITY_REDIS_LOCAL;
    else process.env.E2E_PORTABILITY_REDIS_LOCAL = local;
    if (container === undefined) delete process.env.E2E_PORTABILITY_REDIS_CONTAINER;
    else process.env.E2E_PORTABILITY_REDIS_CONTAINER = container;
    if (path === undefined) delete process.env.PATH;
    else process.env.PATH = path;
    rmSync(bin, { recursive: true, force: true });
  }
});
