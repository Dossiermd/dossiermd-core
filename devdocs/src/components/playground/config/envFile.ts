/**
 * Reading and writing `.env` text the way Docker Compose's `env_file` does for the values a
 * self-hoster writes: `KEY=value`, `#` comments, single quotes (literal), double quotes (with
 * backslash escapes) and an inline ` # comment` after an unquoted value.
 */

export interface EnvEntry {
  line: number;
  key: string;
  value: string;
}

export interface ParsedEnv {
  /** Every setting, later lines winning, as Compose and the app read them. */
  values: Record<string, string>;
  entries: EnvEntry[];
  /** Keys set on more than one line. */
  duplicates: { key: string; lines: number[] }[];
  /** Line numbers that are neither blank, a comment nor KEY=value. */
  badLines: number[];
}

const KEY = /^[A-Za-z_][A-Za-z0-9_.-]*$/;
const ESCAPES: Record<string, string> = { n: "\n", t: "\t", r: "\r", '"': '"', "\\": "\\", $: "$" };

function readValue(raw: string): string | null {
  if (raw.startsWith("'")) {
    const end = raw.indexOf("'", 1);
    return end < 0 ? null : raw.slice(1, end);
  }
  if (raw.startsWith('"')) {
    let out = "";
    for (let i = 1; i < raw.length; i++) {
      const c = raw[i];
      if (c === "\\" && i + 1 < raw.length) {
        const next = raw[i + 1];
        out += ESCAPES[next] ?? `\\${next}`;
        i++;
      } else if (c === '"') {
        return out;
      } else {
        out += c;
      }
    }
    return null;
  }
  const comment = raw.search(/\s#/);
  return (comment >= 0 ? raw.slice(0, comment) : raw).trim();
}

export function parseEnv(text: string): ParsedEnv {
  const values: Record<string, string> = {};
  const entries: EnvEntry[] = [];
  const badLines: number[] = [];
  const seen = new Map<string, number[]>();
  text
    .replace(/^﻿/, "")
    .split(/\r?\n/)
    .forEach((source, index) => {
      const line = index + 1;
      const trimmed = source.trim();
      if (!trimmed || trimmed.startsWith("#")) return;
      const body = trimmed.startsWith("export ") ? trimmed.slice(7).trimStart() : trimmed;
      const eq = body.indexOf("=");
      const key = eq > 0 ? body.slice(0, eq).trim() : "";
      const value = eq > 0 ? readValue(body.slice(eq + 1).trimStart()) : null;
      if (!KEY.test(key) || value === null) {
        badLines.push(line);
        return;
      }
      values[key] = value;
      entries.push({ line, key, value });
      seen.set(key, [...(seen.get(key) ?? []), line]);
    });
  const duplicates = [...seen].filter(([, lines]) => lines.length > 1).map(([key, lines]) => ({ key, lines }));
  return { values, entries, duplicates, badLines };
}

/** Settings whose value is a credential. Their values are masked and never shown in a finding. */
export function isSecretKey(key: string): boolean {
  return /(SECRET|TOKEN|PASSWORD|MASTER_KEY|ACCESS_KEY|ROLE_ID)/i.test(key);
}

export const MASK = "••••••••••••";

/**
 * The same text with every credential replaced by a mask, line for line, so the reader can
 * see the shape of the file without the secrets. Passwords inside URLs are masked too.
 */
export function maskEnvText(text: string): string {
  return text
    .split("\n")
    .map((source) => {
      const m = /^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_.-]*)(\s*=\s*)(.*)$/.exec(source);
      if (!m) return source;
      const [, lead, key, eq, rest] = m;
      if (isSecretKey(key)) return rest.trim() && !/^(['"])\1$/.test(rest.trim()) ? `${lead}${key}${eq}${MASK}` : source;
      return `${lead}${key}${eq}${rest.replace(/(:\/\/[^:/@\s]*:)[^@\s]+@/g, `$1${MASK}@`)}`;
    })
    .join("\n");
}

/**
 * A value as it must be written so Compose and the app read it back unchanged. Plain values go
 * as they are; anything with spaces, `#`, `$` or quotes goes in single quotes, which neither
 * Compose nor the app expands. Returns null for a value that contains a single quote or a line
 * break, which this lab will not try to escape.
 */
export function quoteValue(value: string): string | null {
  if (/['\r\n]/.test(value)) return null;
  if (/^[A-Za-z0-9_.@:/+=,\-]*$/.test(value)) return value;
  return `'${value}'`;
}
