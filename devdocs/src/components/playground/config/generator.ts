/**
 * Builds a complete .env from the repository's .env.example and a few answers, the way
 * `scripts/make_env.py` and the install guide do by hand: every line of the example stays, and the
 * answers replace the lines of the same name. Pure: the template text and the secrets come in
 * as arguments, so the tests can run it with fixed secrets.
 */
import { privateAddressError } from "../../generator/generator";
import { quoteValue } from "./envFile";
import { urlPort, urlsplit } from "./urls";

export type Purpose = "local" | "server";
export type KeyBackend = "service" | "local";
export type Access = "private" | "internet";
export type EmailChoice = "smtp" | "none";

export interface Answers {
  purpose: Purpose;
  access: Access;
  privateAddress: string;
  appAddress: string;
  consoleAddress: string;
  installName: string;
  keyBackend: KeyBackend;
  email: EmailChoice;
  smtpHost: string;
  smtpPort: string;
  smtpUser: string;
  smtpPassword: string;
  emailFrom: string;
  controller: string;
  termsUrl: string;
  privacyUrl: string;
  malwareScanning: boolean;
  mealPhotos: boolean;
  keepComments: boolean;
}

export const DEFAULT_ANSWERS: Answers = {
  purpose: "server",
  access: "private",
  privateAddress: "",
  appAddress: "https://app.example.com",
  consoleAddress: "https://admin.example.com:7402",
  installName: "home",
  keyBackend: "service",
  email: "smtp",
  smtpHost: "",
  smtpPort: "587",
  smtpUser: "",
  smtpPassword: "",
  emailFrom: "",
  controller: "",
  termsUrl: "",
  privacyUrl: "",
  malwareScanning: false,
  mealPhotos: false,
  keepComments: true,
};

export interface Secrets {
  masterKey: string;
  jwtSecret: string;
  kmsServiceToken: string;
  kmsWorkerToken: string;
  kmsProbeToken: string;
  aiServiceToken: string;
  parserRunnerToken: string;
  postgresPassword: string;
  epoch: string;
}

export type FieldName = keyof Answers;

export interface Generated {
  text: string;
  /** Problems with the answers, by question. Copy and Download wait until there are none. */
  errors: Partial<Record<FieldName, string>>;
  /** For the local key backend under Compose: what docker-compose.override.yml must add. */
  override: string | null;
  /** How the checker should read this file. */
  run: "compose" | "compose-local";
}

// --- secrets -----------------------------------------------------------------------------------

type Random = (length: number) => Uint8Array;

const browserRandom: Random = (length) => crypto.getRandomValues(new Uint8Array(length));

function base64(bytes: Uint8Array): string {
  let binary = "";
  for (const b of bytes) binary += String.fromCharCode(b);
  return btoa(binary);
}

/** What Python's secrets.token_urlsafe(48) produces: 48 random bytes, URL-safe base64, no padding. */
export function tokenUrlsafe(random: Random = browserRandom): string {
  return base64(random(48)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** A random (version 4) UUID, for DM_AUTH_DEPLOYMENT_EPOCH. */
export function uuid4(random: Random = browserRandom): string {
  const b = random(16);
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const hex = [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/**
 * Every secret the .env needs, made with the browser's cryptographic random number generator
 * (crypto.getRandomValues). Nothing here is sent, stored or logged.
 */
export function makeSecrets(random: Random = browserRandom): Secrets {
  const tokens = new Set<string>();
  while (tokens.size < 7) tokens.add(tokenUrlsafe(random));
  const [jwtSecret, kmsServiceToken, kmsWorkerToken, kmsProbeToken, aiServiceToken, parserRunnerToken, postgresPassword] = [
    ...tokens,
  ];
  return {
    masterKey: base64(random(32)),
    jwtSecret,
    kmsServiceToken,
    kmsWorkerToken,
    kmsProbeToken,
    aiServiceToken,
    parserRunnerToken,
    postgresPassword,
    epoch: uuid4(random),
  };
}

// --- answers -----------------------------------------------------------------------------------

const HOST = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/;

/** An address as the settings need it: https://host or https://host:port, nothing more. */
export function normaliseAddress(input: string): { value?: string; host?: string; error?: string } {
  let text = input.trim();
  if (!text) return { error: "Enter the address." };
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(text)) text = `https://${text}`;
  const parts = urlsplit(text);
  if (!parts || urlPort(parts) === "error") return { error: "This is not an address." };
  if (parts.scheme !== "https") return { error: "Use an https:// address. The install guide serves both apps over HTTPS." };
  if (parts.username !== null || parts.query || parts.fragment || (parts.path && parts.path !== "/")) {
    return { error: "Use only the scheme and the host, such as https://app.example.com, with no path." };
  }
  const host = parts.hostname ?? "";
  if (host === "localhost" || host.endsWith(".localhost")) return { error: "Use your server's own name, not localhost." };
  if (/^[0-9.]+$/.test(host) || host.includes(":")) return { error: "Use a host name, not an IP address. Passkeys need a name." };
  if (!HOST.test(host)) return { error: "Use a full host name, such as app.example.com." };
  const port = urlPort(parts);
  const suffix = port === null || port === 443 ? "" : `:${port}`;
  return { value: `https://${host}${suffix}`, host };
}

function optionalHttps(input: string): { value?: string; error?: string } {
  const text = input.trim();
  if (!text) return {};
  const parts = urlsplit(text);
  if (!parts || parts.scheme !== "https" || !parts.hostname) return { error: "Use a full https:// address." };
  return { value: text };
}

type Assignment = [key: string, value: string];

function serverAssignments(a: Answers, s: Secrets, errors: Generated["errors"]): Assignment[] {
  const app = normaliseAddress(a.appAddress);
  const admin = normaliseAddress(a.consoleAddress);
  if (app.error) errors.appAddress = app.error;
  if (admin.error) errors.consoleAddress = admin.error;
  if (app.value && admin.value && app.host === admin.host) {
    errors.consoleAddress = "Use a different host from the web app, such as admin.example.com.";
  }
  const name = a.installName.trim();
  if (name === "development" || !/^[a-z0-9][a-z0-9-]{0,31}$/.test(name)) {
    errors.installName = "Use lowercase letters, digits and hyphens, up to 32 characters, and not development.";
  }
  const appUrl = app.value ?? "";
  // compose.selfhost.yml serves the console on its own port, whatever port is typed.
  const adminUrl = admin.host ? `https://${admin.host}:7402` : "";
  const out: Assignment[] = [
    // compose.selfhost.yml reads these three itself.
    ["COMPOSE_FILE", "compose.selfhost.yml"],
    ["DM_APP_HOST", app.host ?? ""],
    ["DM_ADMIN_HOST", admin.host ?? ""],
    ["DM_ENVIRONMENT", "production"],
    ["DM_AUTO_CREATE_SCHEMA", "false"],
    ["DM_MASTER_KEY", s.masterKey],
    ["DM_JWT_SECRET", s.jwtSecret],
    ["DM_KMS_SERVICE_TOKEN", s.kmsServiceToken],
    ["DM_KMS_WORKER_TOKEN", s.kmsWorkerToken],
    ["DM_KMS_PROBE_TOKEN", s.kmsProbeToken],
    ["DM_AI_SERVICE_TOKEN", s.aiServiceToken],
    ["DM_PARSER_RUNNER_TOKEN", s.parserRunnerToken],
    ["DM_POSTGRES_PASSWORD", s.postgresPassword],
    ["DM_SESSION_MODE", "enforce"],
    ["DM_BROWSER_COOKIE_MODE", "secure"],
    ["DM_AUTH_DEPLOYMENT_EPOCH", s.epoch],
    ["DM_AUTH_REGION", name],
    ["DM_AUTH_USER_ISSUER", appUrl],
    ["DM_AUTH_ADMIN_ISSUER", adminUrl],
    ["DM_AUTH_USER_AUDIENCE", `dossiermd:${name}:user`],
    ["DM_AUTH_ADMIN_AUDIENCE", `dossiermd:${name}:admin`],
    ["DM_WEB_BASE_URL", appUrl],
    ["DM_BROWSER_USER_ORIGINS", JSON.stringify([appUrl])],
    ["DM_BROWSER_ADMIN_ORIGINS", JSON.stringify([adminUrl])],
    ["DM_ADMIN_CONSOLE_ORIGIN", adminUrl],
    ["DM_CORS_ORIGINS", JSON.stringify([appUrl, adminUrl])],
    ["DM_WEBAUTHN_RP_ID", app.host ?? ""],
    ["DM_WEBAUTHN_ORIGINS", appUrl],
    ["DM_CLIENT_IP_MODE", "caddy"],
    ["DM_TRUSTED_PROXY_PEERS", "service:edge"],
  ];
  if (a.access === "private") {
    const address = a.privateAddress.trim();
    const error = address ? privateAddressError(address) : "Enter the server's address on your home network or VPN.";
    if (error) errors.privateAddress = error;
    // Never leave these out: without them the web app is open on every network interface.
    out.push(["DM_EDGE_BIND", error ? "<private address>" : address], ["DM_EDGE_GLOBAL_OPTIONS", "local_certs"]);
  }
  if (a.keyBackend === "local") out.push(["DM_KMS_BACKEND", "local"], ["DM_ALLOW_LOCAL_KMS_IN_PROD", "true"]);
  if (a.email === "smtp") {
    if (!a.smtpHost.trim()) errors.smtpHost = "Enter your SMTP server's host name.";
    if (!/^[0-9]{1,5}$/.test(a.smtpPort.trim()) || Number(a.smtpPort) > 65535) errors.smtpPort = "Enter a port number, usually 587.";
    if (!/^[^@\s]+@[^@\s]+$/.test(a.emailFrom.trim())) errors.emailFrom = "Enter the address mail is sent from.";
    out.push(
      ["DM_EMAIL_BACKEND", "smtp"],
      ["DM_EMAIL_FROM", a.emailFrom.trim()],
      ["DM_SMTP_HOST", a.smtpHost.trim()],
      ["DM_SMTP_PORT", a.smtpPort.trim()],
      ["DM_SMTP_USERNAME", a.smtpUser],
      ["DM_SMTP_PASSWORD", a.smtpPassword],
      ["DM_SMTP_USE_TLS", "true"],
    );
  } else {
    // Without proof of an address, only invited people may sign up.
    out.push(["DM_EMAIL_BACKEND", "console"], ["DM_EMAIL_VERIFICATION", "false"], ["DM_SIGNUP_MODE", "invite"]);
  }
  if (a.controller.trim()) out.push(["DM_ACCOUNT_POLICY_CONTROLLER", a.controller.trim()]);
  for (const [field, key] of [
    ["termsUrl", "DM_ACCOUNT_TERMS_URL"],
    ["privacyUrl", "DM_ACCOUNT_PRIVACY_URL"],
  ] as const) {
    const url = optionalHttps(a[field]);
    if (url.error) errors[field] = url.error;
    if (url.value) out.push([key, url.value]);
  }
  return out;
}

const QUOTED_FIELDS: Partial<Record<string, FieldName>> = {
  DM_SMTP_USERNAME: "smtpUser",
  DM_SMTP_PASSWORD: "smtpPassword",
  DM_SMTP_HOST: "smtpHost",
  DM_EMAIL_FROM: "emailFrom",
  DM_ACCOUNT_POLICY_CONTROLLER: "controller",
  DM_ACCOUNT_TERMS_URL: "termsUrl",
  DM_ACCOUNT_PRIVACY_URL: "privacyUrl",
};

// --- writing the file --------------------------------------------------------------------------

/**
 * Applies `assignments` to the template: an active `KEY=` line is replaced, a commented-out
 * `# KEY=` example is switched on in place, and anything else is added at the end.
 */
export function applyToTemplate(template: string, assignments: Assignment[], keepComments: boolean): string {
  const lines = template.replace(/\r\n/g, "\n").split("\n");
  const added: string[] = [];
  for (const [key, value] of assignments) {
    const line = `${key}=${value}`;
    const active = lines.findIndex((l) => l.startsWith(`${key}=`));
    if (active >= 0) {
      lines[active] = line;
      continue;
    }
    const commented = lines.findIndex((l) => new RegExp(`^#\\s*${key}=`).test(l));
    if (commented >= 0) lines[commented] = line;
    else added.push(line);
  }
  if (added.length) lines.push("# --- Added by the config lab ---", ...added, "");
  let out = lines;
  if (!keepComments) {
    out = lines.filter((l) => !l.trimStart().startsWith("#")).filter((l, i, all) => l.trim() || (i > 0 && all[i - 1].trim()));
    while (out.length && !out[0].trim()) out.shift();
  }
  const text = out.join("\n");
  return text.endsWith("\n") ? text : `${text}\n`;
}

export function generateEnv(template: string, answers: Answers, secrets: Secrets): Generated {
  const errors: Generated["errors"] = {};
  let assignments: Assignment[];
  if (answers.purpose === "local") {
    // What `python3 scripts/make_env.py --dev` writes.
    assignments = [
      ["DM_MASTER_KEY", secrets.masterKey],
      ["DM_JWT_SECRET", secrets.jwtSecret],
      ["DM_KMS_SERVICE_TOKEN", secrets.kmsServiceToken],
      ["DM_KMS_WORKER_TOKEN", secrets.kmsWorkerToken],
      ["DM_KMS_PROBE_TOKEN", secrets.kmsProbeToken],
      ["DM_AI_SERVICE_TOKEN", secrets.aiServiceToken],
      ["DM_PARSER_RUNNER_TOKEN", secrets.parserRunnerToken],
      ["DM_POSTGRES_PASSWORD", secrets.postgresPassword],
    ];
  } else {
    assignments = serverAssignments(answers, secrets, errors);
  }
  if (answers.malwareScanning) assignments.push(["DM_CLAMAV_HOST", "clamav"], ["COMPOSE_PROFILES", "scan"]);
  if (answers.mealPhotos) assignments.push(["DM_AI_VISION_MODEL", "qwen2.5vl:3b"]);
  const written = assignments.map(([key, value]): Assignment => {
    const field = QUOTED_FIELDS[key];
    if (!field) return [key, value];
    const quoted = quoteValue(value);
    if (quoted === null) {
      errors[field] = "This lab cannot write a value with a single quote or a line break. Set this one by hand.";
      return [key, ""];
    }
    return [key, quoted];
  });
  const local = answers.purpose === "server" && answers.keyBackend === "local";
  return {
    text: applyToTemplate(template, written, answers.keepComments),
    errors,
    override: local ? LOCAL_KEY_OVERRIDE : null,
    run: local ? "compose-local" : "compose",
  };
}

/** From "Use another backend" in the KMS sidecar guide: keep the key in the API and worker. */
export const LOCAL_KEY_OVERRIDE = `services:
  kms:
    profiles: ["kms"]
  api:
    environment:
      DM_KMS_BACKEND: local
      DM_MASTER_KEY: \${DM_MASTER_KEY}
  worker:
    environment:
      DM_KMS_BACKEND: local
      DM_MASTER_KEY: \${DM_MASTER_KEY}
`;
