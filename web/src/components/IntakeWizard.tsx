import { ChevronLeft, ChevronRight, Plus, Trash2 } from "lucide-react";
import { type ReactNode, useMemo, useState } from "react";
import { DecimalInput } from "@/components/DecimalInput";
import { QuestionnaireAttribution } from "@/components/QuestionnaireAttribution";
import { Button } from "@/components/ui/button";
import { Disclosure } from "@/components/ui/disclosure";
import { Spinner } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { bandForScore, canStartQuestionnaire, previewScore, severityBadgeClass } from "@/lib/questionnaires";
import type { Schemas } from "@/lib/schema";
import type { QuestionnaireDef } from "@/lib/types";
import { cn, parseNumber } from "@/lib/utils";

/** Twins: Android VoiceCard.kt and iOS UI/VoiceCard.swift. */
export function PrivateCreationNote() {
  return <p className="text-sm text-muted-foreground">New items follow this family's privacy setting.</p>;
}

type Catalog = Schemas["IntakeCatalogOut"];
type Group = Schemas["IntakeGroup"];
type FieldDef = Schemas["IntakeField"];
type ConditionSystem = Schemas["IntakeConditionSystem"];
type Concept = Schemas["IntakeConcept"];
type Answers = Schemas["IntakeAnswers"];
type ConditionAnswer = Schemas["IntakeConditionAnswer"];

// A repeatable-list row while editing — loosely typed (strings/booleans keyed by field id);
// coerced to the strict answer shape only at submit (buildPayload). Number fields are held
// as raw strings so a half-typed value doesn't fight the input.
type Row = Record<string, string | boolean>;

/** The coded concept a ticked condition carries. Prefer ICD-10, else SNOMED, else free text. */
function conceptCode(c: Concept): Pick<ConditionAnswer, "code_system" | "code"> {
  if (c.icd10) return { code_system: "icd10", code: c.icd10 };
  if (c.snomed) return { code_system: "snomed", code: c.snomed };
  return {};
}

/** One catalog field rendered as its control. `value`/`onChange` are the loose editing value. */
function FieldControl({
  field,
  value,
  onChange,
  idPrefix,
}: {
  field: FieldDef;
  value: string | boolean | undefined;
  onChange: (v: string | boolean | undefined) => void;
  idPrefix: string;
}) {
  const id = `${idPrefix}-${field.id}`;
  const label = field.optional ? field.label : `${field.label} *`;
  switch (field.kind) {
    case "choice":
      return (
        <Field label={label} htmlFor={id}>
          <Select
            id={id}
            value={typeof value === "string" ? value : ""}
            onChange={(e) => onChange(e.target.value || undefined)}
          >
            <option value="">—</option>
            {(field.options ?? []).map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </Select>
        </Field>
      );
    case "date":
      return (
        <Field label={label} htmlFor={id}>
          <Input
            id={id}
            type="date"
            value={typeof value === "string" ? value : ""}
            onChange={(e) => onChange(e.target.value || undefined)}
          />
        </Field>
      );
    case "number":
      if (field.id === "dose") {
        const raw = typeof value === "string" ? value : "";
        return <DecimalInput id={id} label={label} value={raw} onChange={onChange}
          error={raw.trim() && parseNumber(raw) === null ? "Enter a number using a dot or comma." : undefined} />;
      }
      return (
        <Field label={label} htmlFor={id}>
          <Input
            id={id}
            type="number"
            inputMode="numeric"
            value={typeof value === "string" ? value : ""}
            onChange={(e) => onChange(e.target.value || undefined)}
          />
        </Field>
      );
    case "bool":
      return (
        <label className="flex items-center gap-2.5 rounded-md border bg-card px-3 py-2 text-sm">
          <Switch checked={value === true} onCheckedChange={(c) => onChange(c)} />
          {field.label}
        </label>
      );
    default: // "text" | "concept" — free text always works
      return (
        <Field label={label} htmlFor={id}>
          <Input
            id={id}
            value={typeof value === "string" ? value : ""}
            onChange={(e) => onChange(e.target.value || undefined)}
            placeholder={field.kind === "concept" ? "Type to describe" : undefined}
          />
        </Field>
      );
  }
}

/** A flat-fields group (demographics, lifestyle) — each question is one control. */
function FieldsStep({
  group,
  values,
  setValue,
}: {
  group: Group;
  values: Record<string, string | boolean | undefined>;
  setValue: (fieldId: string, v: string | boolean | undefined) => void;
}) {
  return (
    <div className="space-y-3">
      {(group.questions ?? []).map((q) => (
        <FieldControl
          key={q.id}
          field={q}
          value={values[q.id]}
          onChange={(v) => setValue(q.id, v)}
          idPrefix={`fld-${group.key}`}
        />
      ))}
    </div>
  );
}

/** The common-health-issues checklist grouped by body system + a free-text "other" adder. */
function ConditionsStep({
  systems,
  selected,
  toggle,
  custom,
  addCustom,
  removeCustom,
}: {
  systems: ConditionSystem[];
  selected: Set<string>;
  toggle: (c: Concept) => void;
  custom: string[];
  addCustom: (label: string) => void;
  removeCustom: (label: string) => void;
}) {
  const [draft, setDraft] = useState("");
  const submitDraft = () => {
    const v = draft.trim();
    if (v) {
      addCustom(v);
      setDraft("");
    }
  };
  return (
    <div className="space-y-2">
      {systems.map((sys) => {
        const count = sys.items?.filter((i) => selected.has(i.label)).length ?? 0;
        return (
          <Disclosure key={sys.key} label={count > 0 ? `${sys.label} · ${count}` : sys.label}>
            <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
              {(sys.items ?? []).map((item) => (
                <label
                  key={item.label}
                  className="flex items-center gap-2 rounded-md border bg-card px-3 py-2 text-sm"
                >
                  <input
                    type="checkbox"
                    checked={selected.has(item.label)}
                    onChange={() => toggle(item)}
                  />
                  {item.label}
                </label>
              ))}
            </div>
          </Disclosure>
        );
      })}

      <div className="rounded-xl border bg-card p-3">
        <p className="mb-2 text-sm font-medium">Something else?</p>
        {custom.length > 0 && (
          <div className="mb-2 flex flex-wrap gap-1.5">
            {custom.map((label) => (
              <span
                key={label}
                className="inline-flex items-center gap-1 rounded-full border bg-muted px-2.5 py-1 text-xs"
              >
                {label}
                <button
                  type="button"
                  aria-label={`Remove ${label}`}
                  onClick={() => removeCustom(label)}
                  className="text-muted-foreground hover:text-foreground"
                >
                  <Trash2 className="size-3" />
                </button>
              </span>
            ))}
          </div>
        )}
        <div className="flex items-center gap-2">
          <Input
            aria-label="Add another condition"
            placeholder="Add another condition"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                submitDraft();
              }
            }}
          />
          <Button type="button" variant="outline" onClick={submitDraft} disabled={!draft.trim()}>
            <Plus /> Add
          </Button>
        </div>
      </div>
    </div>
  );
}

/** A repeatable-list group (medications, allergies, procedures, family history, vaccines). */
function ListStep({
  group,
  rows,
  setRows,
}: {
  group: Group;
  rows: Row[];
  setRows: (rows: Row[]) => void;
}) {
  const entryFields = group.entry_fields ?? [];
  // Singular noun for the "Add" button, from the plural group label.
  const singular = group.label.replace(/s$/i, "").toLowerCase();
  const update = (i: number, fieldId: string, v: string | boolean | undefined) =>
    setRows(rows.map((r, ri) => (ri === i ? { ...r, [fieldId]: v ?? "" } : r)));
  return (
    <div className="space-y-3">
      {rows.length === 0 && (
        <p className="rounded-md border border-dashed py-4 text-center text-sm text-muted-foreground">
          None added yet.
        </p>
      )}
      {rows.map((row, i) => (
        <div key={i} className="space-y-3 rounded-xl border bg-card p-3">
          <div className="flex items-center justify-between">
            <p className="text-sm font-medium">
              {group.label} {i + 1}
            </p>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-8"
              aria-label={`Remove ${singular} ${i + 1}`}
              onClick={() => setRows(rows.filter((_, ri) => ri !== i))}
            >
              <Trash2 />
            </Button>
          </div>
          {entryFields.map((f) => (
            <FieldControl
              key={f.id}
              field={f}
              value={row[f.id]}
              onChange={(v) => update(i, f.id, v)}
              idPrefix={`row-${group.key}-${i}`}
            />
          ))}
        </div>
      ))}
      <Button type="button" variant="outline" onClick={() => setRows([...rows, {}])}>
        <Plus /> Add {singular}
      </Button>
    </div>
  );
}

/** An optional embedded scored screener (e.g. AUDIT-C) — reuses the assessment
 *  render + live-preview. Only present when the caller supplies the definitions (the
 *  authenticated flow); the public filler skips screeners. */
function ScreenerStep({
  def,
  answers,
  setAnswer,
}: {
  def: QuestionnaireDef;
  answers: Record<string, number>;
  setAnswer: (qid: string, value: number | undefined) => void;
}) {
  const score = previewScore(answers);
  const band = bandForScore(def, score);
  const complete = def.questions.every((q) => q.id in answers);
  return (
    <div className="space-y-5">
      <p className="text-sm text-muted-foreground">{def.description}</p>
      <QuestionnaireAttribution attribution={def.attribution} />
      {def.questions.map((q, qi) =>
        q.input === "count" ? (
          <div key={q.id}>
            <label htmlFor={`sc-${def.key}-${q.id}`} className="mb-2 block text-sm font-medium">
              {qi + 1}. {q.text}
            </label>
            <div className="flex items-center gap-2">
              <Input
                id={`sc-${def.key}-${q.id}`}
                type="number"
                inputMode="numeric"
                min={q.count_min}
                max={q.count_max}
                className="max-w-[8rem]"
                value={q.id in answers ? String(answers[q.id]) : ""}
                onChange={(e) => {
                  const v = Number.parseInt(e.target.value, 10);
                  setAnswer(
                    q.id,
                    Number.isInteger(v) && v >= q.count_min && v <= q.count_max ? v : undefined,
                  );
                }}
              />
              <span className="text-xs text-muted-foreground">
                {q.count_min}–{q.count_max}
              </span>
            </div>
          </div>
        ) : (
          <fieldset key={q.id} role="radiogroup" aria-labelledby={`sc-${def.key}-${q.id}`}>
            <legend id={`sc-${def.key}-${q.id}`} className="mb-2 text-sm font-medium">
              {qi + 1}. {q.text}
            </legend>
            <div className="grid gap-1.5">
              {q.options.map((o) => {
                const active = answers[q.id] === o.value;
                return (
                  <button
                    key={o.value}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    onClick={() => setAnswer(q.id, o.value)}
                    className={cn(
                      "flex items-center justify-between rounded-md border px-3 py-2 text-left text-sm transition",
                      active ? "border-primary bg-primary/10 font-medium" : "bg-card hover:bg-accent",
                    )}
                  >
                    <span>{o.label}</span>
                    <span className="text-xs text-muted-foreground">{o.value}</span>
                  </button>
                );
              })}
            </div>
          </fieldset>
        ),
      )}
      <div className="flex items-center justify-between rounded-md border bg-muted/40 px-3 py-2">
        <span className="text-sm text-muted-foreground">
          Score so far
          <span className="ml-1 font-semibold text-foreground">
            {score} / {def.max_score}
          </span>
        </span>
        {complete && band && (
          <span
            className={cn(
              "rounded-full border px-2 py-0.5 text-xs font-medium",
              severityBadgeClass(band.severity),
            )}
          >
            {band.label}
          </span>
        )}
      </div>
      <p className="text-xs text-muted-foreground">
        Optional — leave blank to skip. Only counted if every question is answered.
      </p>
    </div>
  );
}

type WizardStep = { type: "group"; group: Group } | { type: "screener"; def: QuestionnaireDef };

/**
 * ONE generic health-history intake wizard, rendered from the Tier-0 `catalog` (never
 * hardcoded). It collects answers across stepped sections into a single `IntakeAnswers`
 * object and calls `onSubmit` ONCE. It drives BOTH the authenticated local flow (owner
 * in-app) AND the public filler — the parent supplies the chrome (a Dialog with its own
 * DialogTitle, or a page Card) and the submit behaviour, so this component is
 * chrome-agnostic. `screenerDefs` (authenticated flow only) enables the optional embedded
 * scored screeners; the public flow omits them.
 */
export function IntakeWizard({
  catalog,
  onSubmit,
  submitting,
  editsLocked = false,
  submitLabel = "Submit",
  reviewNote,
  screenerDefs,
  renderContent,
}: {
  catalog: Catalog;
  onSubmit: (answers: Answers) => void;
  submitting?: boolean;
  editsLocked?: boolean;
  submitLabel?: string;
  reviewNote?: ReactNode;
  screenerDefs?: QuestionnaireDef[];
  renderContent?: (content: ReactNode) => ReactNode;
}) {
  // group.key -> {fieldId: value}   (demographics, lifestyle)
  const [fields, setFields] = useState<Record<string, Record<string, string | boolean | undefined>>>(
    {},
  );
  // group.key -> repeatable rows     (medications, allergies, procedures, family_history, immunizations)
  const [lists, setLists] = useState<Record<string, Row[]>>({});
  // ticked common conditions (by label) + custom free-text conditions
  const [checkedConditions, setCheckedConditions] = useState<Map<string, ConditionAnswer>>(new Map());
  const [customConditions, setCustomConditions] = useState<string[]>([]);
  // screener key -> {questionId: value}
  const [screeners, setScreeners] = useState<Record<string, Record<string, number>>>({});

  const steps: WizardStep[] = useMemo(() => {
    const out: WizardStep[] = catalog.groups.map((group) => ({ type: "group", group }));
    if (screenerDefs?.length) {
      const referenced = new Set(catalog.groups.flatMap((g) => g.screeners ?? []));
      for (const def of screenerDefs) {
        if (referenced.has(def.key) && canStartQuestionnaire(def)) out.push({ type: "screener", def });
      }
    }
    return out;
  }, [catalog, screenerDefs]);

  const total = steps.length + 1; // + review
  const [index, setIndex] = useState(0);
  const onReview = index >= steps.length;
  const current = steps[index];

  const setFieldValue = (groupKey: string, fieldId: string, v: string | boolean | undefined) =>
    setFields((prev) => ({ ...prev, [groupKey]: { ...(prev[groupKey] ?? {}), [fieldId]: v } }));
  const setRows = (groupKey: string, rows: Row[]) =>
    setLists((prev) => ({ ...prev, [groupKey]: rows }));
  const toggleCondition = (c: Concept) =>
    setCheckedConditions((prev) => {
      const next = new Map(prev);
      if (next.has(c.label)) next.delete(c.label);
      else next.set(c.label, { label: c.label, display: c.label, ...conceptCode(c) });
      return next;
    });
  const setScreenerAnswer = (key: string, qid: string, value: number | undefined) =>
    setScreeners((prev) => {
      const q = { ...(prev[key] ?? {}) };
      if (value === undefined) delete q[qid];
      else q[qid] = value;
      return { ...prev, [key]: q };
    });

  // Live per-domain counts for the progress footer + the review summary.
  const conditionCount = checkedConditions.size + customConditions.length;
  const rowCount = (key: string) => (lists[key] ?? []).filter((r) => rowHasRequired(r, key)).length;
  const rowHasRequired = (row: Row, key: string) => {
    const g = catalog.groups.find((x) => x.key === key);
    const required = (g?.entry_fields ?? []).filter((f) => !f.optional);
    return required.every((f) => {
      const v = row[f.id];
      return typeof v === "string" ? v.trim() !== "" : v === true;
    });
  };

  const invalidDose = (lists.medications ?? []).some((row) =>
    typeof row.dose === "string" && row.dose.trim() !== "" && parseNumber(row.dose) === null);

  function buildPayload(): Answers {
    const answers: Answers = {};

    // fields groups (demographics, lifestyle) — drop blanks; omit if empty.
    for (const g of catalog.groups) {
      if (g.kind !== "fields") continue;
      const raw = fields[g.key] ?? {};
      const obj: Record<string, string> = {};
      for (const f of g.questions ?? []) {
        const v = raw[f.id];
        if (typeof v === "string" && v.trim()) obj[f.id] = v.trim();
      }
      if (Object.keys(obj).length) (answers as Record<string, unknown>)[g.key] = obj;
    }

    // conditions checklist + custom free-text.
    const conditions: ConditionAnswer[] = [
      ...checkedConditions.values(),
      ...customConditions.map((label) => ({ label })),
    ];
    if (conditions.length) answers.conditions = conditions;

    // list groups — coerce field types, drop blank/incomplete rows.
    for (const g of catalog.groups) {
      if (g.kind !== "list") continue;
      const cleaned = (lists[g.key] ?? [])
        .map((row) => cleanRow(row, g.entry_fields ?? []))
        .filter((row) => rowIncludable(row, g.entry_fields ?? []));
      if (cleaned.length) (answers as Record<string, unknown>)[g.key] = cleaned;
    }

    // screeners — only fully-answered ones (partial ones the server would reject anyway).
    const screenerOut = (screenerDefs ?? [])
      .filter(canStartQuestionnaire)
      .filter((def) => {
        const a = screeners[def.key] ?? {};
        return def.questions.length > 0 && def.questions.every((q) => q.id in a);
      })
      .map((def) => ({ key: def.key, answers: screeners[def.key] }));
    if (screenerOut.length) answers.screeners = screenerOut;

    return answers;
  }

  const content = (
    <fieldset className="space-y-4 min-w-0" aria-label="Health history answers" disabled={editsLocked}>
      {/* Progress — a segment per step + review; filled up to the current index. */}
      <div className="flex items-center gap-1" aria-hidden>
        {Array.from({ length: total }).map((_, i) => (
          <span
            key={i}
            className={cn("h-1.5 flex-1 rounded-full", i <= index ? "bg-primary" : "bg-muted")}
          />
        ))}
      </div>

      {onReview ? (
        <div className="space-y-3">
          <p className="font-serif text-lg">Review &amp; submit</p>
          <ul className="divide-y rounded-xl border bg-card text-sm">
            <SummaryRow label="Conditions" count={conditionCount} />
            {catalog.groups
              .filter((g) => g.kind === "list")
              .map((g) => (
                <SummaryRow key={g.key} label={g.label} count={rowCount(g.key)} />
              ))}
            {(screenerDefs ?? []).filter(canStartQuestionnaire).map((def) => {
              const a = screeners[def.key] ?? {};
              const done = def.questions.length > 0 && def.questions.every((q) => q.id in a);
              return (
                <li key={def.key} className="flex items-center justify-between px-3 py-2">
                  <span>{def.short_name || def.name}</span>
                  <span className="text-muted-foreground">{done ? "Completed" : "Skipped"}</span>
                </li>
              );
            })}
          </ul>
          {invalidDose && <p role="alert" className="text-sm text-destructive">Enter a valid medication dose before submitting. Go back to Medications to correct it.</p>}
          <PrivateCreationNote />
          {reviewNote && <p className="text-sm text-muted-foreground">{reviewNote}</p>}
        </div>
      ) : current.type === "group" ? (
        <div className="space-y-3">
          <div>
            <p className="font-serif text-lg">{current.group.label}</p>
            {current.group.description && (
              <p className="text-sm text-muted-foreground">{current.group.description}</p>
            )}
          </div>
          {current.group.kind === "fields" ? (
            <FieldsStep
              group={current.group}
              values={fields[current.group.key] ?? {}}
              setValue={(fieldId, v) => setFieldValue(current.group.key, fieldId, v)}
            />
          ) : current.group.kind === "conditions" ? (
            <ConditionsStep
              systems={current.group.by_system ?? []}
              selected={new Set(checkedConditions.keys())}
              toggle={toggleCondition}
              custom={customConditions}
              addCustom={(label) =>
                setCustomConditions((prev) =>
                  prev.some((p) => p.toLowerCase() === label.toLowerCase()) ? prev : [...prev, label],
                )
              }
              removeCustom={(label) =>
                setCustomConditions((prev) => prev.filter((p) => p !== label))
              }
            />
          ) : (
            <ListStep
              group={current.group}
              rows={lists[current.group.key] ?? []}
              setRows={(rows) => setRows(current.group.key, rows)}
            />
          )}
        </div>
      ) : (
        <div className="space-y-3">
          <p className="font-serif text-lg">{current.def.name}</p>
          <ScreenerStep
            def={current.def}
            answers={screeners[current.def.key] ?? {}}
            setAnswer={(qid, value) => setScreenerAnswer(current.def.key, qid, value)}
          />
        </div>
      )}

      {/* Footer: Back · Skip section · Next / Submit. */}
      <div className="flex items-center justify-between gap-2 pt-1">
        {index > 0 ? (
          <Button variant="ghost" onClick={() => setIndex((i) => i - 1)} disabled={submitting}>
            <ChevronLeft /> Back
          </Button>
        ) : (
          <span />
        )}
        <div className="flex items-center gap-2">
          {!onReview && (
            <Button variant="ghost" onClick={() => setIndex((i) => i + 1)}>
              Skip section
            </Button>
          )}
          {onReview ? (
            <Button onClick={() => { if (!invalidDose) onSubmit(buildPayload()); }} disabled={submitting || invalidDose}>
              {submitting && <Spinner className="size-4 text-primary-foreground" />}
              {submitLabel}
            </Button>
          ) : (
            <Button onClick={() => setIndex((i) => i + 1)}>
              {index === steps.length - 1 ? "Review" : "Next"} <ChevronRight />
            </Button>
          )}
        </div>
      </div>
    </fieldset>
  );
  return renderContent ? renderContent(content) : content;
}

function SummaryRow({ label, count }: { label: string; count: number }) {
  return (
    <li className="flex items-center justify-between px-3 py-2">
      <span>{label}</span>
      <span className={count > 0 ? "font-medium" : "text-muted-foreground"}>
        {count > 0 ? `${count} added` : "None"}
      </span>
    </li>
  );
}

/** Coerce an editing row into the strict answer shape (numbers→number, bool→true, else str). */
function cleanRow(row: Row, entryFields: FieldDef[]): Record<string, string | number | boolean> {
  const out: Record<string, string | number | boolean> = {};
  for (const f of entryFields) {
    const v = row[f.id];
    if (v === undefined || v === "" || v === false) continue;
    if (f.kind === "number") {
      const n = f.id === "dose" ? parseNumber(String(v)) : Number(v);
      if (n !== null && Number.isFinite(n)) out[f.id] = n;
    } else if (f.kind === "bool") {
      if (v === true) out[f.id] = true;
    } else {
      out[f.id] = String(v).trim();
    }
  }
  return out;
}

/** A row is includable iff its required (non-optional) fields are all present. */
function rowIncludable(
  row: Record<string, string | number | boolean>,
  entryFields: FieldDef[],
): boolean {
  return entryFields
    .filter((f) => !f.optional)
    .every((f) => {
      const v = row[f.id];
      return typeof v === "string" ? v.trim() !== "" : v !== undefined && v !== false;
    });
}
