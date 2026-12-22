// Pure logic of the configuration generator: answers in, file text out. The templates live in
// templates.json, which tests/test_devdocs_generator.py reads too and pins against the code and
// the install guide. Keep the rendering rule here identical to the one described in its
// "_format" key (and implemented again, in a few lines, by that test).
import data from "./templates.json";

export type Answers = Record<string, string>;
type When = Record<string, string | string[]>;

export interface Option {
  value: string;
  label: string;
  hint: string;
  /** Shown under the question while this option is chosen. */
  warning?: string;
}
export interface Question {
  id: string;
  legend: string;
  default: string;
  when?: When;
  options: Option[];
}
export interface Field {
  id: string;
  label: string;
  default: string;
  kind: "host" | "email" | "port" | "text" | "url" | "version" | "ip";
  derive?: "emailFrom" | "smtpHost" | "termsUrl" | "privacyUrl";
  optional?: boolean;
  when?: When;
  hint?: string;
}
export interface Placeholder {
  match: string;
  covers?: string[];
  label: string;
  how: string;
  command?: string;
}
interface Part {
  when?: When;
  lines: string[];
}
export interface FileTemplate {
  id: string;
  name: string;
  path: string;
  language: "ini" | "yaml" | "bash";
  when?: When;
  parts: Part[];
}
export interface RenderedFile {
  id: string;
  name: string;
  path: string;
  language: FileTemplate["language"];
  text: string;
}

export const QUESTIONS = data.questions as Question[];
export const FIELDS = data.fields as Field[];
export const PLACEHOLDERS = data.placeholders as Placeholder[];
const FILES = data.files as FileTemplate[];
const CONSTANTS = data.constants as Record<string, string>;

export function defaultAnswers(): Answers {
  return Object.fromEntries(QUESTIONS.map((q) => [q.id, q.default]));
}

export function matches(when: When | undefined, answers: Answers): boolean {
  if (!when) return true;
  return Object.entries(when).every(([key, value]) =>
    Array.isArray(value) ? value.includes(answers[key]) : answers[key] === value,
  );
}

/** The registrable part of the web app's host: app.example.com gives example.com. */
function baseDomain(host: string): string {
  const labels = host.split(".");
  return labels.length >= 3 ? labels.slice(1).join(".") : host;
}

/** The value a field takes while its input is empty. */
export function fieldDefault(field: Field, appHost: string): string {
  const base = baseDomain(appHost);
  switch (field.derive) {
    case "emailFrom":
      return `dossiermd@${base}`;
    case "smtpHost":
      return `smtp.${base}`;
    case "termsUrl":
      return `https://${base}/terms`;
    case "privacyUrl":
      return `https://${base}/privacy`;
    default:
      return field.default;
  }
}

/** Removes line breaks and other control characters, which would add lines to a file. */
export function clean(value: string): string {
  // eslint-disable-next-line no-control-regex
  return value.replace(/[\u0000-\u001f\u007f]/g, "").trim();
}

/** Every template variable, from the typed inputs (empty means the default). */
export function variables(inputs: Record<string, string>): Record<string, string> {
  const appHost = clean(inputs.appHost ?? "") || fieldDefault(FIELDS[0], "");
  const vars: Record<string, string> = { ...CONSTANTS };
  for (const field of FIELDS) {
    const typed = clean(inputs[field.id] ?? "");
    // A public address must not reach the files: it would publish a server meant to be private.
    const refused = field.kind === "ip" && fieldError(field, typed, vars) !== null;
    vars[field.id] = refused || !typed ? fieldDefault(field, appHost) : typed;
  }
  return vars;
}

/** The files these answers produce. A file none of whose parts apply is left out. */
export function render(answers: Answers, vars: Record<string, string>): RenderedFile[] {
  return FILES.filter((file) => matches(file.when, answers)).flatMap((file) => {
    const lines = file.parts.filter((p) => matches(p.when, answers)).flatMap((p) => p.lines);
    if (lines.length === 0) return [];
    const text = `${lines.join("\n")}\n`.replace(/\{\{(\w+)\}\}/g, (_, name: string) => vars[name] ?? "");
    return [{ id: file.id, name: file.name, path: file.path, language: file.language, text }];
  });
}

const HOST = /^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const EMAIL = /^[^\s@<>"]+@[^\s@<>"]+\.[^\s@<>"]+$/;
const URL = /^https?:\/\/[^\s"'<>#$\\]+$/;
const VERSION = /^\d{1,4}\.\d{1,4}\.\d{1,4}$/;
const IPV4 = /^(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)$/;

/** Home networks (RFC 1918) and the range Tailscale gives its devices (RFC 6598). */
const PRIVATE_IPV4 = /^(?:10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.)/;

/** Why an address cannot be the private one a server listens on, or null. */
export function privateAddressError(value: string): string | null {
  if (!IPV4.test(value)) return "Use the server's IPv4 address, such as 192.168.1.20.";
  return PRIVATE_IPV4.test(value)
    ? null
    : "This address is not private, so it could put your server on the internet. Use its address on your home network or VPN.";
}

/** A plain-language problem with one typed value, or null. Empty inputs use the default. */
export function fieldError(field: Field, raw: string, vars: Record<string, string>): string | null {
  const value = clean(raw);
  if (!value) return null;
  switch (field.kind) {
    case "host":
      if (!HOST.test(value)) {
        return "Use a lowercase DNS name such as app.example.com, without https:// or a path.";
      }
      if (field.id === "adminHost" && value === vars.appHost) {
        return "The console needs its own name, different from the web app's.";
      }
      return null;
    case "email":
      return EMAIL.test(value) ? null : "Use an address such as dossiermd@example.com.";
    case "port": {
      const port = Number(value);
      return /^\d{1,5}$/.test(value) && port >= 1 && port <= 65535 ? null : "Use a port number from 1 to 65535.";
    }
    case "url":
      return URL.test(value) ? null : "Use a full address that starts with https://.";
    case "version":
      return VERSION.test(value) ? null : "Use a release number such as 0.2.0, without the v.";
    case "ip":
      return privateAddressError(value);
    case "text":
      return /[#"'\\$]/.test(value) ? "Leave out #, $, quotes and backslashes: .env would read them differently." : null;
  }
}

/** The placeholders still present in the files, in the order of PLACEHOLDERS. */
export function openPlaceholders(files: RenderedFile[]): Placeholder[] {
  const all = files.map((f) => f.text).join("\n");
  return PLACEHOLDERS.filter((p) => (p.covers ?? [p.match]).some((m) => all.includes(m)));
}

export function countPlaceholders(text: string): number {
  return text.match(/<[a-z0-9 ]+>/g)?.length ?? 0;
}
