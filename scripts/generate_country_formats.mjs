#!/usr/bin/env node
// Static policy ↔ app/country_formats.py, web/ui country twins and account_format_v1.json.
// Only --refresh consults ICU. Default/--check validates committed bytes on any Node 24 patch.
import assert from "node:assert/strict";
import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const toolchain = { node: "24.18.1", icu: "78.3", cldr: "48.0" };
const policyPath = "app/data/country_formats.v1.json";
const read = path => readFileSync(resolve(root, path), "utf8");
const write = (path, text) => {
  mkdirSync(dirname(resolve(root, path)), { recursive: true });
  writeFileSync(resolve(root, path), text);
};
const json = value => JSON.stringify(value, null, 2) + "\n";

function countryCodes() {
  const sources = [
    ["web/src/lib/countries.ts", /\{ code: "([A-Z]{2})", name:/g],
    ["android/app/src/main/java/com/dossiermd/ui/Countries.kt", /"([A-Z]{2})" to "/g],
    ["ios/DossierMD/UI/Countries.swift", /\("([A-Z]{2})", "/g],
    ["app/localization.py", /"([A-Z]{2})"/g],
  ];
  const lists = sources.map(([path, pattern]) => {
    const source = read(path).split("COUNTRY_ALIASES")[0];
    const codes = [...source.matchAll(pattern)].map(match => match[1]).sort();
    assert.equal(codes.length, 249, `${path}: expected 249 countries`);
    assert.equal(new Set(codes).size, 249, `${path}: duplicate country`);
    return codes;
  });
  for (const codes of lists) assert.deepEqual(codes, lists[0], "country universes differ");
  return lists[0];
}

function refresh(codes) {
  for (const [name, version] of Object.entries(toolchain)) {
    assert.equal(process.versions[name], version, `--refresh requires ${name} ${version}`);
  }
  const countries = {};
  const sample = new Date("2026-10-19T08:05:00Z");
  const options = {
    year: "numeric", month: "2-digit", day: "2-digit", calendar: "gregory",
    numberingSystem: "latn", timeZone: "UTC",
  };
  const dateOrder = (formatter, code) => {
    const fields = formatter.formatToParts(sample)
      .map(part => part.type).filter(type => ["year", "month", "day"].includes(type));
    assert.equal(fields.length, 3, `${code}: missing date fields`);
    assert.equal(new Set(fields).size, 3, `${code}: repeated date fields`);
    return fields.map(field => field[0]).join("");
  };
  for (const code of codes) {
    const locale = `en-${code}`;
    const formatter = new Intl.DateTimeFormat(locale, options);
    let order = dateOrder(formatter, code);
    let resolvedLocale = formatter.resolvedOptions().locale;
    let source = "english_region";
    if (resolvedLocale === "en") {
      const likelyLocale = new Intl.Locale(`und-${code}`).maximize();
      const regionalFormatter = new Intl.DateTimeFormat(likelyLocale, options);
      const regionalLocale = regionalFormatter.resolvedOptions().locale;
      const regionalOrder = dateOrder(regionalFormatter, code);
      if (new Intl.Locale(regionalLocale).language === likelyLocale.language &&
          likelyLocale.language !== "en" && ["dmy", "mdy", "ymd"].includes(regionalOrder)) {
        order = regionalOrder;
        resolvedLocale = regionalLocale;
        source = "region_language";
      } else {
        order = "dmy";
        resolvedLocale = null;
        source = "default";
      }
    }
    assert.ok(["dmy", "mdy", "ymd"].includes(order), `${code}: unsupported date order`);
    const cycle = new Intl.Locale(locale).getHourCycles()[0];
    assert.ok(["h11", "h12", "h23", "h24"].includes(cycle), `${code}: unknown hour cycle`);
    countries[code] = {
      date_order: order, hour_cycle: ["h11", "h12"].includes(cycle) ? "h12" : "h24",
      resolved_locale: resolvedLocale, date_order_source: source,
    };
  }
  return { version: 1, toolchain, countries };
}

function validate(policy, codes) {
  assert.deepEqual(Object.keys(policy), ["version", "toolchain", "countries"], "policy fields drift");
  assert.equal(policy.version, 1, "unknown policy version");
  assert.deepEqual(policy.toolchain, toolchain, "policy toolchain metadata drift");
  assert.deepEqual(Object.keys(policy.countries), codes, "policy country universe/order drift");
  for (const [code, row] of Object.entries(policy.countries)) {
    assert.deepEqual(Object.keys(row), ["date_order", "hour_cycle", "resolved_locale", "date_order_source"], `${code}: row fields`);
    assert.ok(["dmy", "mdy", "ymd"].includes(row.date_order), `${code}: date order`);
    assert.ok(["h12", "h24"].includes(row.hour_cycle), `${code}: hour cycle`);
    assert.ok(["english_region", "region_language", "default"].includes(row.date_order_source), `${code}: date order source`);
    assert.ok(row.date_order_source === "default" ? row.resolved_locale === null
      : typeof row.resolved_locale === "string" && row.resolved_locale.length > 0, `${code}: resolved locale`);
  }
  assert.equal(policy.countries.GB.date_order, "dmy");
  assert.equal(policy.countries.GB.hour_cycle, "h24");
  assert.equal(policy.countries.US.date_order, "mdy");
  assert.equal(policy.countries.US.hour_cycle, "h12");
}

function copies(policy) {
  const entries = Object.entries(policy.countries);
  const comment = "Generated by scripts/generate_country_formats.mjs from app/data/country_formats.v1.json (v1).";
  const cldr = "Derived from Unicode CLDR data, Copyright (c) 1991-2025 Unicode, Inc., Unicode License v3 (see NOTICE).";
  return {
    "web/src/lib/countryFormats.ts":
      `// ${comment}\n// ${cldr}\n// ↔ Android ui/CountryFormats.kt ↔ iOS UI/CountryFormats.swift; tests/fixtures/account_format_v1.json.\n` +
      'export const COUNTRY_FORMATS: Readonly<Record<string, readonly ["dmy" | "mdy" | "ymd", "h12" | "h24"]>> = Object.freeze({\n' +
      entries.map(([code, row]) => `  "${code}": ["${row.date_order}", "${row.hour_cycle}"],`).join("\n") + "\n});\n",
    "android/app/src/main/java/com/dossiermd/ui/CountryFormats.kt":
      `package com.dossiermd.ui\n\n// ${comment}\n// ${cldr}\n// ↔ web/src/lib/countryFormats.ts ↔ iOS UI/CountryFormats.swift; tests/fixtures/account_format_v1.json.\n` +
      "val COUNTRY_FORMATS: Map<String, Pair<String, String>> = mapOf(\n" +
      entries.map(([code, row]) => `    "${code}" to ("${row.date_order}" to "${row.hour_cycle}"),`).join("\n") + "\n)\n",
    "ios/DossierMD/UI/CountryFormats.swift":
      `// ${comment}\n// ${cldr}\n// ↔ web/src/lib/countryFormats.ts ↔ Android ui/CountryFormats.kt; tests/fixtures/account_format_v1.json.\n` +
      "let COUNTRY_FORMATS: [String: (String, String)] = [\n" +
      entries.map(([code, row]) => `    "${code}": ("${row.date_order}", "${row.hour_cycle}"),`).join("\n") + "\n]\n",
  };
}

try {
  const args = process.argv.slice(2);
  assert.ok(args.length === 0 || (args.length === 1 && ["--check", "--refresh"].includes(args[0])), "usage: generate_country_formats.mjs [--check|--refresh]");
  const codes = countryCodes();
  const refreshing = args[0] === "--refresh";
  const policy = refreshing ? refresh(codes) : JSON.parse(read(policyPath));
  validate(policy, codes);
  // Canonical bytes also reject duplicate JSON keys, which JSON.parse alone would hide.
  const outputs = { [policyPath]: json(policy), ...copies(policy) };
  for (const [path, expected] of Object.entries(outputs)) {
    if (refreshing) write(path, expected);
    else assert.equal(read(path), expected, `${path}: committed policy/generated bytes drift`);
  }
  process.stdout.write(`Country formats v1: ${codes.length} countries ${refreshing ? "refreshed" : "verified"}.\n`);
} catch (error) {
  process.stderr.write(`${error.message}\n`);
  process.exitCode = 1;
}
