import type { MedicalRecord } from "./types";

/**
 * When two condition records are "the same condition" for one person. TWIN: backend
 * `app/services/condition_identity.py` (the authority, a 409 `condition_exists`) <-> Android
 * `ui/ConditionIdentity.kt` <-> iOS `UI/ConditionIdentity.swift`. The client copy only lets
 * the picker mark "Already added" before the server has to refuse.
 *
 * Identity is the catalogue code when BOTH records carry one in the same system, else the
 * normalised name (lowercased, trimmed, whitespace collapsed).
 */
export interface ConditionKey {
  name: string;
  codeSystem: string | null;
  code: string | null;
}

/** Shown on a picker row for a condition the person already has. Byte-identical on every client. */
export const ALREADY_ADDED_LABEL = "Already added";
export const CONDITION_EXISTS_CODE = "condition_exists";

export const normaliseConditionName = (name: string): string =>
  name.normalize("NFC").replace(/[\s\u0085]+/g, " ").trim().toLowerCase();

export function conditionKey(title: string, codeSystem?: string | null, code?: string | null): ConditionKey {
  const coded = !!codeSystem && !!code && code.trim() !== "";
  return {
    name: normaliseConditionName(title),
    codeSystem: coded ? codeSystem!.trim().toLowerCase() : null,
    code: coded ? code!.trim().toLowerCase() : null,
  };
}

export function sameCondition(a: ConditionKey, b: ConditionKey): boolean {
  if (a.code !== null && b.code !== null && a.codeSystem === b.codeSystem) return a.code === b.code;
  return a.name !== "" && a.name === b.name;
}

/**
 * Groups ONE person's condition records: for each key, the index of the first key that is the same
 * condition. Records with the same code are placed together first, then uncoded ones, so a title never
 * pulls one code apart whatever the order, and two different codes in one system never share a group.
 * TWIN: Android `ui/ConditionIdentity.kt` <-> iOS `UI/ConditionIdentity.swift`, pinned on
 * `condition_groups` in `tests/fixtures/family_history_v1.json`.
 */
export function conditionGroups(keys: readonly ConditionKey[]): number[] {
  const conflicts = (a: ConditionKey, b: ConditionKey) =>
    a.code !== null && b.code !== null && a.codeSystem === b.codeSystem && a.code !== b.code;
  const all = keys.map((_, i) => i);
  const byCode = new Map<string, number[]>();
  for (const i of all) {
    if (keys[i].code === null) continue;
    const code = `${keys[i].codeSystem}|${keys[i].code}`;
    byCode.set(code, [...(byCode.get(code) ?? []), i]);
  }
  const groups: number[][] = [];
  for (const part of [...byCode.values(), ...all.filter((i) => keys[i].code === null).map((i) => [i])]) {
    const group = groups.find(
      (g) =>
        part.some((i) => g.some((j) => sameCondition(keys[i], keys[j]))) &&
        !part.some((i) => g.some((j) => conflicts(keys[i], keys[j]))),
    );
    if (group) group.push(...part);
    else groups.push(part);
  }
  const first = [...all];
  for (const g of groups) for (const i of g) first[i] = Math.min(...g);
  return first;
}

/** The local calendar day as ISO, for the "ending in the future is still active" rule. */
export function localIsoDay(now: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** Active = no end date, or an end date still in the future. Mirrors the server's `is_active_condition`. */
export const isActiveCondition = (endedOn: string | null | undefined, today: string = localIsoDay()): boolean =>
  !endedOn || endedOn > today;

/**
 * The person's ACTIVE condition with this identity that a NEW record would duplicate. A new
 * record that is itself resolved (`newEndedOn` in the past) duplicates nothing, exactly as on
 * the server. When several match, the oldest by diagnosis date wins (undated last, ties to the
 * later row of the newest-first list): the closest the client gets to the server's oldest-created
 * copy, which is the one the hub list keeps. The 409's `record_id` is the exact one.
 */
export function activeConditionMatch(
  records: readonly MedicalRecord[],
  title: string,
  codeSystem?: string | null,
  code?: string | null,
  newEndedOn?: string | null,
  today: string = localIsoDay(),
): MedicalRecord | undefined {
  if (!isActiveCondition(newEndedOn, today)) return undefined;
  const key = conditionKey(title, codeSystem, code);
  const matches = records.filter(
    (r) => r.record_type === "condition" && isActiveCondition(r.ended_on, today) &&
      sameCondition(key, conditionKey(r.title, r.code_system, r.code)),
  );
  let oldest: MedicalRecord | undefined;
  for (const r of matches) {
    if (!oldest || (r.occurred_on ?? "9999") <= (oldest.occurred_on ?? "9999")) oldest = r;
  }
  return oldest;
}

/** The server's own refusal sentence, so a lost-race 409 reads the same on every client. */
export const CONDITION_EXISTS_MESSAGE = "That condition is already on this person's record.";

/** Byte-identical on every client. */
export const conditionExistsCopy = (personName: string): string =>
  `${personName} already has this condition on their record.`;

/** The existing record's id when `err` is the server's `condition_exists` 409, else null. */
export function conditionExistsRecordId(err: unknown): string | null {
  const e = err as { status?: unknown; detail?: unknown } | null;
  const d = e?.detail as { code?: unknown; record_id?: unknown } | null | undefined;
  return e?.status === 409 && d?.code === CONDITION_EXISTS_CODE && typeof d.record_id === "string"
    ? d.record_id : null;
}
