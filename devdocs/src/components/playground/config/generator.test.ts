import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { checkEnv, decodedKeyLength } from "./checks";
import { parseEnv } from "./envFile";
import { DEFAULT_ANSWERS, generateEnv, makeSecrets, normaliseAddress, tokenUrlsafe, uuid4, type Answers } from "./generator";

const TEMPLATE = readFileSync(fileURLToPath(new URL("../../../../../.env.example", import.meta.url)), "utf-8");
const SMTP: Answers = {
  ...DEFAULT_ANSWERS,
  privateAddress: "192.168.1.20",
  smtpHost: "smtp.example.com",
  emailFrom: "dossiermd@example.com",
  smtpUser: "user",
  smtpPassword: "pass word $HOME #1",
};

describe("secrets", () => {
  it("makes them in the formats the code requires", () => {
    const s = makeSecrets();
    expect(atob(s.masterKey)).toHaveLength(32);
    expect(decodedKeyLength(s.masterKey)).toBe(32);
    for (const t of [s.jwtSecret, s.kmsServiceToken, s.kmsWorkerToken, s.kmsProbeToken, s.aiServiceToken, s.parserRunnerToken, s.postgresPassword]) {
      expect(t).toMatch(/^[A-Za-z0-9_-]{64}$/);
    }
    expect(new Set([s.kmsServiceToken, s.kmsWorkerToken, s.kmsProbeToken]).size).toBe(3);
    expect(s.epoch).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  });

  it("encodes a token as token_urlsafe(48) does", () => {
    // 0xfb 0xef 0xbe is "++++" in standard base64 and 0xff is "////": both alphabets swap.
    const plus = Uint8Array.from({ length: 48 }, (_, i) => [0xfb, 0xef, 0xbe][i % 3]);
    expect(tokenUrlsafe(() => plus)).toBe("-".repeat(64));
    expect(tokenUrlsafe(() => new Uint8Array(48).fill(0xff))).toBe("_".repeat(64));
    expect(uuid4(() => new Uint8Array(16))).toBe("00000000-0000-4000-8000-000000000000");
  });

  it("makes new ones every time", () => {
    expect(makeSecrets().masterKey).not.toBe(makeSecrets().masterKey);
  });
});

describe("the generated file", () => {
  it("keeps every line of .env.example and passes the checks", () => {
    const out = generateEnv(TEMPLATE, SMTP, makeSecrets());
    expect(out.errors).toEqual({});
    const example = parseEnv(TEMPLATE).values;
    const values = parseEnv(out.text).values;
    for (const key of Object.keys(example)) expect(values).toHaveProperty(key);
    expect(values.DM_SMTP_PASSWORD).toBe("pass word $HOME #1");
    expect(checkEnv(values, { run: out.run }).refusals).toEqual([]);
  });

  it("passes the checks for every combination of the answers", () => {
    for (const keyBackend of ["service", "local"] as const) {
      for (const email of ["smtp", "none"] as const) {
        for (const extra of [false, true]) {
          const a: Answers = { ...SMTP, keyBackend, email, malwareScanning: extra, mealPhotos: extra, keepComments: !extra };
          const out = generateEnv(TEMPLATE, a, makeSecrets());
          expect(out.errors).toEqual({});
          expect(checkEnv(parseEnv(out.text).values, { run: out.run }).refusals).toEqual([]);
        }
      }
    }
    const local = generateEnv(TEMPLATE, { ...SMTP, purpose: "local" }, makeSecrets());
    expect(checkEnv(parseEnv(local.text).values, { run: local.run }).refusals).toEqual([]);
  });

  it("writes enforce, which web sign-in needs, on both paths", () => {
    for (const purpose of ["local", "server"] as const) {
      const out = generateEnv(TEMPLATE, { ...SMTP, purpose }, makeSecrets());
      expect(parseEnv(out.text).values.DM_SESSION_MODE).toBe("enforce");
    }
  });

  it("switches on commented examples in place and adds the rest at the end", () => {
    const out = generateEnv(TEMPLATE, { ...SMTP, malwareScanning: true }, makeSecrets());
    expect(out.text).toMatch(/^DM_CLAMAV_HOST=clamav$/m);
    expect(out.text).not.toMatch(/^# DM_CLAMAV_HOST=/m);
    expect(out.text).toMatch(/# --- Added by the config lab ---\nCOMPOSE_PROFILES=scan\n/);
  });

  it("drops the comments on request", () => {
    const secrets = makeSecrets();
    const out = generateEnv(TEMPLATE, { ...SMTP, keepComments: false }, secrets);
    expect(out.text).not.toMatch(/^#/m);
    expect(out.text).not.toMatch(/\n\n\n/);
    expect(parseEnv(out.text).values).toEqual(parseEnv(generateEnv(TEMPLATE, SMTP, secrets).text).values);
  });

  it("gives the Compose override for the local key backend", () => {
    const out = generateEnv(TEMPLATE, { ...SMTP, keyBackend: "local" }, makeSecrets());
    expect(out.run).toBe("compose-local");
    expect(out.override).toContain("DM_MASTER_KEY: ${DM_MASTER_KEY}");
    expect(generateEnv(TEMPLATE, SMTP, makeSecrets()).override).toBeNull();
  });
});

describe("answers", () => {
  it("normalises an address", () => {
    expect(normaliseAddress("app.example.com")).toEqual({ value: "https://app.example.com", host: "app.example.com" });
    expect(normaliseAddress("https://App.Example.com/")).toEqual({ value: "https://app.example.com", host: "app.example.com" });
    expect(normaliseAddress("https://app.example.com:443").value).toBe("https://app.example.com");
    expect(normaliseAddress("https://app.example.com:8443").value).toBe("https://app.example.com:8443");
    for (const bad of ["", "http://app.example.com", "https://localhost", "https://10.0.0.5", "https://app.example.com/dm", "example"]) {
      expect(normaliseAddress(bad).error, bad).toBeTruthy();
    }
  });

  it("names the question that needs an answer", () => {
    const out = generateEnv(TEMPLATE, { ...DEFAULT_ANSWERS, consoleAddress: "app.example.com", installName: "Home" }, makeSecrets());
    expect(Object.keys(out.errors).sort()).toEqual(["consoleAddress", "emailFrom", "installName", "privateAddress", "smtpHost"]);
  });

  it("keeps the server private unless the reader chooses the internet", () => {
    const values = (a: Partial<Answers>) => parseEnv(generateEnv(TEMPLATE, { ...SMTP, ...a }, makeSecrets()).text).values;
    expect(DEFAULT_ANSWERS.access).toBe("private");
    expect(values({})).toMatchObject({ DM_EDGE_BIND: "192.168.1.20", DM_EDGE_GLOBAL_OPTIONS: "local_certs" });
    for (const bad of ["", "203.0.113.5", "0.0.0.0", "app.example.com"]) {
      const out = generateEnv(TEMPLATE, { ...SMTP, privateAddress: bad }, makeSecrets());
      expect(out.errors.privateAddress, bad).toBeTruthy();
      expect(parseEnv(out.text).values.DM_EDGE_BIND, bad).toBe("<private address>");
    }
    expect(values({ access: "internet" })).not.toHaveProperty("DM_EDGE_BIND");
    expect(values({ access: "internet" })).not.toHaveProperty("DM_EDGE_GLOBAL_OPTIONS");
  });

  it("refuses a value it cannot quote safely", () => {
    const out = generateEnv(TEMPLATE, { ...SMTP, smtpPassword: "it's" }, makeSecrets());
    expect(out.errors.smtpPassword).toBeTruthy();
    expect(out.text).not.toContain("it's");
  });
});
