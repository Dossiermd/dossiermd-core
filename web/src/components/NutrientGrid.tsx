import type { UpperLimitMap } from "@/components/NutrientAssessment";
import {
  formatNutrientValue,
  MICRONUTRIENT_KEYS,
  NUTRIENT_COPY,
  NUTRIENT_LABELS,
  NUTRIENT_UNITS,
  type NutrientStatus,
  type NutrientTargets,
  nutrientStatus,
  SECONDARY_MACRO_KEYS,
  type UpperLimitAssessment,
  upperLimitMessage,
} from "@/lib/nutrition";
import { DividedList, ListRow, StatusPill } from "@/components/ui/section";
import type { NutrientView } from "@/lib/prefs";
import type { Nutrients } from "@/lib/types";

/** Status → pill copy + tone. "Not tracked" is deliberately not a failure colour: it means
 *  the foods logged carry no data for this nutrient, which is not the user's doing. */
const STATUS_META: Record<NutrientStatus, { label: string; pill: string; bar: string }> = {
  over: { label: "Over", pill: "bg-amber-500/15 text-amber-700 dark:text-amber-400", bar: "bg-amber-500" },
  met: { label: "On target", pill: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400", bar: "bg-primary" },
  partial: { label: "Partial", pill: "bg-sky-500/15 text-sky-700 dark:text-sky-400", bar: "bg-primary" },
  low: { label: "Low", pill: "bg-muted text-muted-foreground", bar: "bg-primary/60" },
  untracked: { label: "Not tracked", pill: "bg-muted text-muted-foreground", bar: "bg-muted-foreground/20" },
};

/** Micronutrient goal achievement is neutral: reaching a reference intake is not a
 *  success claim, and a higher percentage is not a benefit score. A reference upper-limit
 *  caution outranks goal styling. */
const MICRO_MET_META = { label: NUTRIENT_COPY.microMet, pill: "bg-muted text-muted-foreground", bar: "bg-primary/60" };
const ABOVE_META = {
  label: "Above upper limit",
  pill: "bg-amber-500/15 text-amber-700 dark:text-amber-400",
  bar: "bg-amber-500",
};

function metaFor(k: keyof Nutrients, status: NutrientStatus, limit: UpperLimitAssessment | undefined) {
  if (limit?.status === "above") return ABOVE_META;
  return MICRONUTRIENT_KEYS.includes(k) && status === "met" ? MICRO_MET_META : STATUS_META[status];
}

function pctOf(value: number, target: number | undefined): number | null {
  if (target == null || target <= 0) return null;
  return Math.round((value / target) * 100);
}

function LimitNote({ limit }: { limit: UpperLimitAssessment | undefined }) {
  const note = upperLimitMessage(limit);
  if (!note) return null;
  const above = limit?.status === "above";
  return (
    <span className={`mt-1 block text-[11.5px] ${above ? "font-semibold text-amber-800 dark:text-amber-300" : "text-muted-foreground"}`}>
      {note}
    </span>
  );
}

function NutrientTile({
  k,
  value,
  target,
  status,
  limit,
}: {
  k: keyof Nutrients;
  value: number;
  target: number | undefined;
  status: NutrientStatus;
  limit: UpperLimitAssessment | undefined;
}) {
  const meta = metaFor(k, status, limit);
  const pct = pctOf(value, target);
  const unit = NUTRIENT_UNITS[k];
  const above = limit?.status === "above";
  return (
    <div className={`rounded-xl border bg-card p-3 ${above ? "border-amber-500" : "border-border"}`}>
      <p className="truncate text-[12px] font-semibold text-muted-foreground">{NUTRIENT_LABELS[k]}</p>
      {status === "untracked" ? (
        <p className="mt-2 text-[13px] font-medium text-muted-foreground">Not tracked</p>
      ) : (
        <>
          <p className="mt-1 text-xl font-bold tabular-nums">{pct != null ? `${pct}%` : formatNutrientValue(value)}</p>
          {/* Decorative: the numbers below carry the same information as text. Capped at 100%. */}
          <div className="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-muted" aria-hidden>
            <div className={meta.bar} style={{ width: `${Math.min(100, pct ?? 0)}%`, height: "100%" }} />
          </div>
          <p className="mt-1.5 text-[11.5px] tabular-nums text-muted-foreground">
            {formatNutrientValue(value)}
            {target != null ? ` / ${formatNutrientValue(target)}` : ""} {unit}
          </p>
          {meta === MICRO_MET_META && (
            <p className="mt-1 text-[11.5px] text-muted-foreground">{meta.label}</p>
          )}
        </>
      )}
      <LimitNote limit={limit} />
    </div>
  );
}

function NutrientListRow({
  k,
  value,
  target,
  status,
  limit,
}: {
  k: keyof Nutrients;
  value: number;
  target: number | undefined;
  status: NutrientStatus;
  limit: UpperLimitAssessment | undefined;
}) {
  const meta = metaFor(k, status, limit);
  const unit = NUTRIENT_UNITS[k];
  const amount =
    status === "untracked"
      ? "No logged food carries this nutrient"
      : `${formatNutrientValue(value)}${target != null ? ` / ${formatNutrientValue(target)}` : ""} ${unit}`;
  return (
    <ListRow
      title={NUTRIENT_LABELS[k]}
      subtitle={
        upperLimitMessage(limit) ? (
          <>
            {amount}
            <LimitNote limit={limit} />
          </>
        ) : (
          amount
        )
      }
      trailing={<StatusPill className={meta.pill}>{meta.label}</StatusPill>}
    />
  );
}

function NutrientGroup({
  title,
  keys,
  view,
  values,
  targets,
  declared,
  upperLimits,
}: {
  title: string;
  keys: (keyof Nutrients)[];
  view: NutrientView;
  values: Nutrients;
  targets: NutrientTargets;
  declared: (k: keyof Nutrients) => boolean;
  upperLimits: UpperLimitMap;
}) {
  // Cards is the default view, and a card's "Not tracked" tile carries no explanation on its
  // own (only the list view's row subtitle does) — so when EVERY key in the group is untracked,
  // say once why: the catalog, not a gap in what was logged.
  const allUntracked = keys.every(
    (k) => nutrientStatus(k, values[k] ?? 0, targets[k], declared(k)) === "untracked",
  );
  return (
    <div className="space-y-2.5">
      <div>
        <p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">{title}</p>
        {allUntracked && (
          <p className="mt-0.5 text-xs text-muted-foreground">
            No food you&rsquo;ve logged carries this data yet.
          </p>
        )}
      </div>
      {view === "cards" ? (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {keys.map((k) => (
            <NutrientTile
              key={k}
              k={k}
              value={values[k] ?? 0}
              target={targets[k]}
              status={nutrientStatus(k, values[k] ?? 0, targets[k], declared(k))}
              limit={upperLimits[k]}
            />
          ))}
        </div>
      ) : (
        <DividedList>
          {keys.map((k) => (
            <NutrientListRow
              key={k}
              k={k}
              value={values[k] ?? 0}
              target={targets[k]}
              status={nutrientStatus(k, values[k] ?? 0, targets[k], declared(k))}
              limit={upperLimits[k]}
            />
          ))}
        </DividedList>
      )}
    </div>
  );
}

/**
 * The 15 tracked nutrients (secondary macros + vitamins & minerals) for one day, as tiles
 * (`view="cards"`) or a compact list (`view="list"`). Presentational only — resolved
 * `values`/`targets`/`declared` come from the caller, and the reference upper-limit map from the
 * caller's `NutrientAssessment` owner. Every key always renders; `untracked` is a real,
 * deliberate state (the food catalog carries no micronutrient data until an operator imports
 * one), not a hidden row.
 */
export function NutrientGrid({
  view,
  values,
  targets,
  declared,
  upperLimits = {},
}: {
  view: NutrientView;
  values: Nutrients;
  targets: NutrientTargets;
  declared: (k: keyof Nutrients) => boolean;
  upperLimits?: UpperLimitMap;
}) {
  return (
    <div className="space-y-4">
      <NutrientGroup
        title="Secondary macros"
        keys={SECONDARY_MACRO_KEYS}
        view={view}
        values={values}
        targets={targets}
        declared={declared}
        upperLimits={upperLimits}
      />
      <NutrientGroup
        title="Vitamins & minerals"
        keys={MICRONUTRIENT_KEYS}
        view={view}
        values={values}
        targets={targets}
        declared={declared}
        upperLimits={upperLimits}
      />
    </div>
  );
}
