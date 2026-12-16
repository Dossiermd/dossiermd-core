import { Field, Input, Textarea } from "@/components/ui";
import type { FeatureFlagRules, FlagTargets } from "@/lib/types";

// The one allow/deny targeting editor + summary helpers, shared by the Feature flags page and
// the Integrations page (both write the same `FeatureFlagRules` shape — all/subset/country).

export const EMPTY_TARGETS: FlagTargets = { users: [], families: [], countries: [] };
export const EMPTY_RULES: FeatureFlagRules = { allow: EMPTY_TARGETS, deny: EMPTY_TARGETS };

export function parseList(s: string): string[] {
  return s
    .split(/[\s,]+/)
    .map((x) => x.trim())
    .filter(Boolean);
}

export function targetCount(t: FlagTargets | undefined): number {
  if (!t) return 0;
  return (t.users?.length ?? 0) + (t.families?.length ?? 0) + (t.countries?.length ?? 0);
}

/** A one-line human summary of a flag/integration's on/off + targeting. */
export function summarizeTargeting(rules: FeatureFlagRules, defaultEnabled: boolean): string {
  const allow = targetCount(rules.allow);
  const deny = targetCount(rules.deny);
  if (!allow && !deny) return defaultEnabled ? "On for everyone" : "Off for everyone";
  const base = allow ? "Allowlisted" : defaultEnabled ? "On" : "Off";
  const parts: string[] = [];
  if (allow) parts.push(`allow ${allow}`);
  if (deny) parts.push(`deny ${deny}`);
  return `${base} · ${parts.join(", ")}`;
}

export function TargetsEditor({
  title,
  value,
  onChange,
}: {
  title: string;
  value: FlagTargets;
  onChange: (t: FlagTargets) => void;
}) {
  return (
    <fieldset className="space-y-3 rounded-md border border-border p-3">
      <legend className="px-1 text-sm font-semibold">{title}</legend>
      <Field label="User IDs" hint="One UUID per line (or comma-separated).">
        <Textarea
          rows={2}
          value={(value.users ?? []).join("\n")}
          onChange={(e) => onChange({ ...value, users: parseList(e.target.value) })}
          placeholder="e.g. 1a2b3c4d-…"
        />
      </Field>
      <Field label="Family IDs" hint="One UUID per line (or comma-separated).">
        <Textarea
          rows={2}
          value={(value.families ?? []).join("\n")}
          onChange={(e) => onChange({ ...value, families: parseList(e.target.value) })}
        />
      </Field>
      <Field label="Countries" hint="ISO-3166 alpha-2, comma-separated (e.g. DE, FR).">
        <Input
          value={(value.countries ?? []).join(", ")}
          onChange={(e) =>
            onChange({
              ...value,
              countries: parseList(e.target.value).map((c) => c.toUpperCase()),
            })
          }
        />
      </Field>
    </fieldset>
  );
}
