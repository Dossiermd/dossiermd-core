/**
 * The lab's rules against the shared fixture. tests/test_devdocs_playground_config.py runs the
 * same cases through the real server code; both suites must name the same settings.
 *
 * Generator cases are rebuilt here from their answers and the fixture's fixed secrets, so a
 * change to .env.example or to the generator shows up as a stale case. To refresh them:
 *   UPDATE_CONFIG_LAB_CASES=1 npx vitest run src/components/playground/config
 * then run the Python suite, which checks the refreshed output against the real code.
 */
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { checkEnv, componentEnvs, composeRequired, decodedKeyLength, interpolate, loadRefusals, parseUuid, type Env, type Run } from "./checks";
import { maskEnvText, parseEnv } from "./envFile";
import { generateEnv, type Answers, type Secrets } from "./generator";

const here = (path: string) => fileURLToPath(new URL(path, import.meta.url));
const CASES_PATH = here("./cases.json");
const TEMPLATE = readFileSync(here("../../../../../.env.example"), "utf-8");

interface Case {
  id: string;
  title: string;
  run: Run;
  generator?: Answers;
  env?: Env;
  base?: string;
  set?: Env;
  unset?: string[];
  fail: string[];
  console?: "ok" | "refused";
}

interface Fixture {
  about: string;
  secrets: Secrets;
  values: { setting: string; value: string; ok: boolean }[];
  cases: Case[];
}

const fixture = JSON.parse(readFileSync(CASES_PATH, "utf-8")) as Fixture;
const byId = new Map(fixture.cases.map((c) => [c.id, c]));

function generated(c: Case): { env: Env; errors: object } {
  const out = generateEnv(TEMPLATE, c.generator!, fixture.secrets);
  return { env: parseEnv(out.text).values, errors: out.errors };
}

if (process.env.UPDATE_CONFIG_LAB_CASES === "1") {
  for (const c of fixture.cases) if (c.generator) c.env = generated(c).env;
  writeFileSync(CASES_PATH, `${JSON.stringify(fixture, null, 2)}\n`);
}

function resolve(c: Case): Env {
  if (c.env) return { ...c.env };
  const env = resolve(byId.get(c.base!)!);
  for (const key of c.unset ?? []) delete env[key];
  return { ...env, ...c.set };
}

describe("the shared fixture", () => {
  it.each(fixture.cases.filter((c) => c.generator).map((c) => [c.id, c] as const))(
    "generator case %s is what the generator writes today",
    (_id, c) => {
      const { env, errors } = generated(c);
      expect(errors).toEqual({});
      expect(env).toEqual(c.env);
    },
  );

  it.each(fixture.cases.map((c) => [c.id, c] as const))("%s", (_id, c) => {
    const report = checkEnv(resolve(c), { run: c.run, template: parseEnv(TEMPLATE).values });
    expect(report.refusals).toEqual([...c.fail].sort());
    if (c.console) expect(report.console?.ok ? "ok" : "refused").toBe(c.console);
  });

  it.each(fixture.values.map((v) => [`${v.setting}=${JSON.stringify(v.value)}`, v] as const))("value %s", (_label, v) => {
    expect(loadRefusals({ [v.setting]: v.value })).toEqual(v.ok ? [] : [v.setting]);
  });

  it("has a passing production case built by the generator", () => {
    expect(fixture.cases.some((c) => c.generator && c.env?.DM_ENVIRONMENT === "production" && c.fail.length === 0)).toBe(true);
  });
});

describe("secrets never leak into a report", () => {
  it.each(fixture.cases.map((c) => [c.id, c] as const))("%s", (_id, c) => {
    const env = resolve(c);
    const text = JSON.stringify(checkEnv(env, { run: c.run }));
    for (const value of Object.values(fixture.secrets)) expect(text).not.toContain(value);
    expect(text).not.toContain("test-smtp-password");
  });

  it("masks every secret in the shown file", () => {
    const c = byId.get("server-production")!;
    const masked = maskEnvText(generateEnv(TEMPLATE, c.generator!, fixture.secrets).text);
    for (const value of [...Object.values(fixture.secrets).filter((v) => v !== fixture.secrets.epoch), "test-smtp-password"]) {
      expect(masked).not.toContain(value);
    }
    expect(masked).toContain("DM_SMTP_HOST=smtp.example.com");
    expect(maskEnvText("DM_DATABASE_URL=postgresql://user:hunter2@db/x")).toBe("DM_DATABASE_URL=postgresql://user:••••••••••••@db/x");
  });
});

describe("how Compose shapes what each container sees", () => {
  it("fills an empty value from a ${VAR:-default}", () => {
    expect(interpolate("${A:-x}", { A: "" })).toBe("x");
    expect(interpolate("${A:-x}", { A: "y" })).toBe("y");
    expect(interpolate("${A}", {})).toBe("");
  });

  it("reads a required ${VAR:?message} as the value, with no default", () => {
    expect(interpolate("${A:?run make_env}", { A: "y" })).toBe("y");
    expect(interpolate("${A:?run make_env}", {})).toBe("");
  });

  it("stops at Compose when a required token is missing", () => {
    expect(composeRequired({ DM_KMS_SERVICE_TOKEN: "s", DM_KMS_PROBE_TOKEN: "p" }, "compose").map((f) => f.setting).sort()).toEqual(["DM_AI_SERVICE_TOKEN", "DM_KMS_WORKER_TOKEN", "DM_POSTGRES_PASSWORD"]);
    expect(composeRequired({}, "direct")).toEqual([]);
  });

  it("blanks the master key on the API and the worker, and gives it to the key service", () => {
    const envs = componentEnvs({ DM_MASTER_KEY: "k", DM_KMS_WORKER_TOKEN: "w" }, "compose");
    expect(envs.api?.DM_MASTER_KEY).toBe("");
    expect(envs.worker?.DM_MASTER_KEY).toBe("");
    expect(envs.kms?.DM_MASTER_KEY).toBe("k");
    expect(envs.worker?.DM_KMS_SERVICE_TOKEN).toBe("w");
    expect(envs.api?.DM_KMS_BACKEND).toBe("service");
  });

  it("passes the master key through with the local-key override, and runs no key service", () => {
    const envs = componentEnvs({ DM_MASTER_KEY: "k" }, "compose-local");
    expect(envs.api?.DM_MASTER_KEY).toBe("k");
    expect(envs.api?.DM_KMS_BACKEND).toBe("local");
    expect(envs.kms).toBeUndefined();
  });
});

describe("notes", () => {
  it("warns when a server file does not keep the web app on a private address", () => {
    const warns = (bind?: string) => {
      const { DM_EDGE_BIND: _, ...env } = resolve(byId.get("server-production")!);
      const file = bind === undefined ? env : { ...env, DM_EDGE_BIND: bind };
      return checkEnv(file, { run: "compose" }).notes.some((n) => n.setting === "DM_EDGE_BIND");
    };
    for (const open of [undefined, "", "0.0.0.0", "203.0.113.5", "<private address>"]) expect(warns(open), String(open)).toBe(true);
    for (const kept of ["192.168.1.20", "100.101.102.103", "127.0.0.1"]) expect(warns(kept), kept).toBe(false);
    expect(checkEnv(resolve(byId.get("local-development")!), { run: "compose" }).notes.some((n) => n.setting === "DM_EDGE_BIND")).toBe(false);
  });

  const prod = () => resolve(byId.get("server-production")!);

  it("warns that prepare cannot sign anyone in", () => {
    const local = resolve(byId.get("local-development")!);
    const report = checkEnv({ ...local, DM_SESSION_MODE: "prepare" }, { run: "compose" });
    expect(report.notes.some((n) => n.setting === "DM_SESSION_MODE")).toBe(true);
  });

  it("warns about an environment name the server does not know", () => {
    const report = checkEnv({ ...prod(), DM_ENVIRONMENT: "prod" }, { run: "compose" });
    expect(report.notes.some((n) => n.setting === "DM_ENVIRONMENT")).toBe(true);
  });

  it("says when a changed setting has no effect under Compose", () => {
    const template = parseEnv(TEMPLATE).values;
    const quiet = checkEnv(prod(), { run: "compose", template });
    expect(quiet.notes.filter((n) => n.setting === "DM_DATABASE_URL")).toEqual([]);
    const changed = checkEnv({ ...prod(), DM_DATABASE_URL: "postgresql+asyncpg://u:p@elsewhere/x" }, { run: "compose", template });
    expect(changed.notes.some((n) => n.setting === "DM_DATABASE_URL")).toBe(true);
  });

  it("checks another environment when asked", () => {
    const local = resolve(byId.get("local-development")!);
    expect(checkEnv(local, { run: "compose" }).refusals).toEqual([]);
    // The API stops at its first failing round: loopback cookies, before the production check.
    expect(checkEnv(local, { run: "compose", environment: "production" }).refusals).toEqual(["DM_BROWSER_COOKIE_MODE"]);
  });
});

describe("parsing helpers", () => {
  it("reads a master key as the server does", () => {
    expect(decodedKeyLength(fixture.secrets.masterKey)).toBe(32);
    expect(decodedKeyLength("00".repeat(32))).toBe(32);
    expect(decodedKeyLength("AAAA")).not.toBe(32);
    expect(decodedKeyLength(fixture.secrets.jwtSecret)).not.toBe(32);
  });

  it("reads UUID forms as pydantic does", () => {
    expect(parseUuid("{12345678-1234-1234-1234-123456789abc}")).toBe("12345678123412341234123456789abc");
    expect(parseUuid(" 12345678-1234-1234-1234-123456789abc")).toBeUndefined();
  });

  it("parses .env text as Compose does", () => {
    const parsed = parseEnv("A=1 # note\nB='x # y'\nC=\"a\\nb\"\nexport D=2\nnot a line\nA=3\n");
    expect(parsed.values).toEqual({ A: "3", B: "x # y", C: "a\nb", D: "2" });
    expect(parsed.badLines).toEqual([5]);
    expect(parsed.duplicates).toEqual([{ key: "A", lines: [1, 6] }]);
  });
});
