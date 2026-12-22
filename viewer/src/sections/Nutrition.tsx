import { safeArchiveTarget } from "~/data/fileTargets";
import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Nutrition — the food diary, day by day, against the targets the person set.
 *
 * Everything numeric is the app's (`@/lib/nutrition` for scaling/summing/labels,
 * `@/lib/dri` for the reference intakes), and the macro bars are web's own `MacroBar` —
 * so a day totals the same offline as it did in the app, in the same units.
 *
 * The DRI preset resolves exactly as it does online: the goal's explicit `dri_preset`, else
 * the account country — which the archive carries in its export-time snapshot
 * (`viewer_context.user.country`), so a European archive keeps EU reference values.
 */
import { FoodNutrientReference } from "@/components/FoodNutrientReference";
import { MacroBar } from "@/components/MacroBar";
import { MeasurementChart } from "@/components/MeasurementChart";
import { StatCard } from "@/components/StatCard";
import { EmptyState } from "@/components/ui/feedback";
import { effectiveTargets } from "@/lib/dri";
import {
  ALL_NUTRIENT_KEYS,
  mealLabel,
  consistency,
  dailyTotals,
  emptyNutrients,
  estimatedShare,
  estimatedShareLine,
  foodSourceLabel,
  formatMass,
  formatNutrientValue,
  isApprox,
  lowNutrients,
  mealsFor,
  nutrientGap,
  type FoodEvidence,
  NUTRIENT_COPY,
  NUTRIENT_LABELS,
  NUTRIENT_UNITS,
  nutritionChartData,
  sumNutrients,
  TREND_MACROS,
} from "@/lib/nutrition";
import type { NutritionGoal, NutritionUnits, Nutrients } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { addDays } from "@/lib/workouts";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Card } from "@dossiermd/shared/ui/card";
import { Segmented } from "@dossiermd/shared/ui/section";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { TrendingUp, UtensilsCrossed } from "lucide-react";
import { useMemo, useState } from "react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import type { DatasetRows } from "~/data/datasets";
import { useBoot, useMemberRows } from "~/data/hooks";
import { archivedReference, foodInterpretationFor } from "~/data/nutrientReference";
import { useMemberScope } from "~/data/scope";

type FoodRow = DatasetRows["food_entries"];

export function Nutrition() {
  const boot = useBoot();
  const { memberId, members } = useMemberScope();
  const { rows: entries, status, truncated } = useMemberRows("food_entries", memberId);
  const { rows: goals } = useMemberRows("nutrition_goals", memberId);
  const { rows: presets } = useMemberRows("meal_presets", memberId);
  const [openDay, setOpenDay] = useState<string | null>(null);

  const goal = goals[0] as NutritionGoal | undefined;
  const country = boot?.viewer_context?.user.country ?? null;
  // The family's food-unit system (g vs oz) is a household setting the archive carries.
  const units = (boot?.viewer_context?.family_settings.nutrition_units ??
    "metric") as NutritionUnits;
  const targets = useMemo(() => effectiveTargets(goal, country), [goal, country]);
  const showMember = memberId == null && members.length !== 1;
  // Never sum several people's diets into one day, nor read one person's goal for
  // another — "everyone" partitions by person before any total, goal or assessment.
  const days = useMemo(() => groupByDay(entries, showMember), [entries, showMember]);
  const targetsFor = (member: string) => showMember
    ? effectiveTargets(goals.find((g) => g.member_id === member) as NutritionGoal | undefined, country)
    : targets;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Nutrition"
        subtitle="Every day this archive holds a food diary for, newest first. Open one for its meals."
      />
      {entries.some((e) => isApprox(e.source)) && (
        // The disclosure has to reach whoever READS the numbers, not only whoever entered
        // them — and an archive is read by people who were never in the app.
        <p className="mb-3 rounded-md bg-muted/60 px-3 py-2 text-xs text-muted-foreground">
          Rows marked “Approx” were estimated from a photo or a written description rather
          than measured or looked up. Treat them as rough.
        </p>
      )}
      {entries.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<UtensilsCrossed />}
          loading="Loading the diary…"
          title="No food diary in this archive"
          description="Meals logged in the app appear here with their totals against your targets."
        />
      ) : (
        <div className="space-y-8">
          <NutrientReferenceSection
            entries={entries}
            complete={status === "ready" && !truncated}
            everyone={showMember}
          />
          <section aria-labelledby="nutrition-days">
            <h2
              id="nutrition-days"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Days
            </h2>
            <div className="mt-3 space-y-3">
              {days.map((day) => (
                <DayCard
                  key={`${day.rows[0].member_id}:${day.day}`}
                  day={day}
                  targets={targetsFor(day.rows[0].member_id)}
                  units={units}
                  open={openDay === `${day.rows[0].member_id}:${day.day}`}
                  onToggle={() => {
                    const key = `${day.rows[0].member_id}:${day.day}`;
                    setOpenDay((current) => (current === key ? null : key));
                  }}
                  who={showMember ? name(day.rows[0].member_id) : null}
                />
              ))}
            </div>
          </section>

          {!showMember && <GoalsTable goal={goal} targets={targets} />}
          <MealPresets presets={presets} />
        </div>
      )}
    </div>
  );
}

/** Window choices for the trend chart — matches Sleep's `SLEEP_PERIODS` idiom of a fixed,
 *  small set of round numbers rather than the app's free-form date-range picker. */
const TREND_WINDOWS = [
  { key: 7, label: "7 days" },
  { key: 30, label: "30 days" },
  { key: 90, label: "90 days" },
];

/**
 * Nutrition trends — the multi-day read: a metric-switchable macro trend chart, window
 * averages, a two-figure consistency read, and — from food alone — which tracked nutrients
 * ran short. Mirrors `NutritionTrendsPage` (`web/src/pages/NutritionTrendsPage.tsx`) using the
 * same `dailyTotals`/`consistency`/`nutritionChartData`/`lowNutrients` twins, minus the two
 * things an archive can't carry: hydration history (its `measurements` dataset isn't part of
 * this section) and "Foods commonly high in X" (the food catalog is Tier 2 and excluded from
 * every archive — see `ARCHIVE_EXCLUDED_TABLES` in `app/export/portable.py`). The shortfall
 * chips themselves are pure Tier-1 math over the diary, so they still render; only the
 * catalog lookup behind them is gone, and the note beneath says so.
 *
 * The window is anchored on the diary's OWN latest entry, not the reader's clock — the same
 * reasoning as Sleep's window: a decade-old export's "last 30 days" must be its last 30
 * logged days, never an empty window because "now" has moved on since the export.
 */
export function NutritionTrends() {
  const boot = useBoot();
  const { memberId, members, status: membersStatus } = useMemberScope();
  const { rows: entries, status } = useMemberRows("food_entries", memberId);
  const { rows: goals } = useMemberRows("nutrition_goals", memberId);
  const [windowDays, setWindowDays] = useState(30);
  const [metric, setMetric] = useState<keyof Nutrients>("calories");
  // Every figure below is one person's diary against that person's own targets, so "Everyone"
  // asks for a person instead of adding several people's food together.
  const everyone = memberId == null && members.length > 1;

  const goal = goals[0] as NutritionGoal | undefined;
  const country = boot?.viewer_context?.user.country ?? null;
  const units = (boot?.viewer_context?.family_settings.nutrition_units ??
    "metric") as NutritionUnits;
  const targets = useMemo(() => effectiveTargets(goal, country), [goal, country]);

  const latest = useMemo(
    () =>
      entries.reduce<string | null>(
        (max, e) => (max == null || e.logged_on > max ? e.logged_on : max),
        null,
      ),
    [entries],
  );
  const days = useMemo(
    () => (latest ? dailyTotals(entries, addDays(latest, -(windowDays - 1)), latest) : []),
    [entries, latest, windowDays],
  );
  const loggedDays = useMemo(() => days.filter((d) => d.logged), [days]);
  // Averaged over LOGGED days only — a day nothing was logged is a gap in the diary, not a
  // zero-calorie day, and averaging over it would invent under-eating.
  const avgValues = useMemo(() => {
    if (loggedDays.length === 0) return emptyNutrients();
    const total = sumNutrients(loggedDays.map((d) => d.nutrients));
    const out = emptyNutrients();
    for (const k of ALL_NUTRIENT_KEYS) out[k] = (total[k] ?? 0) / loggedDays.length;
    return out;
  }, [loggedDays]);
  const low = useMemo(
    () => lowNutrients(avgValues, targets, (k) => (avgValues[k] ?? 0) > 0),
    [avgValues, targets],
  );
  const chartData = useMemo(
    () => nutritionChartData(days, metric, memberId ?? members[0]?.id ?? ""),
    [days, metric, memberId, members],
  );
  const cons = useMemo(() => consistency(days, targets, "calories"), [days, targets]);

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Nutrition trends"
        subtitle="Calorie and macro patterns over the diary, windowed from its own last entry."
      />
      {entries.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<TrendingUp />}
          loading="Loading the diary…"
          title="No food diary in this archive"
          description="Log food in the app to see calorie and macro trends here."
        />
      ) : members.length === 0 ? (
        <SectionEmpty
          status={membersStatus}
          icon={<TrendingUp />}
          loading="Loading the diary…"
          title="No people in this archive"
          description="Trends belong to one person, and this archive lists nobody."
        />
      ) : everyone ? (
        <EmptyState
          icon={<TrendingUp />}
          title="Choose one person"
          description="Trends compare one person's food diary with their own targets. Pick a person to see theirs."
        />
      ) : (
        <div className="space-y-6">
          <Segmented
            options={TREND_WINDOWS.map((w) => ({ value: String(w.key), label: w.label }))}
            value={String(windowDays)}
            onChange={(value) => setWindowDays(Number(value))}
          />

          <section aria-labelledby="nutrition-trend">
            <h2
              id="nutrition-trend"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Trend
            </h2>
            <div className="mt-3">
              <Segmented
                size="sm"
                options={TREND_MACROS.map((m) => ({ value: m.key, label: m.label }))}
                value={metric}
                onChange={setMetric}
              />
            </div>
            <Card className="mt-3 p-4">
              {loggedDays.length === 0 ? (
                <p className="text-sm text-muted-foreground">
                  Nothing logged in this window.
                </p>
              ) : (
                <MeasurementChart
        spokenTrend
                  data={chartData}
                  showControls={false}
                  cumulative
                  yLabel={`${NUTRIENT_LABELS[metric]} (${NUTRIENT_UNITS[metric]})`}
                  xLabel="Date"
                  target={targets[metric] ?? null}
                />
              )}
            </Card>
          </section>

          <section aria-labelledby="nutrition-trend-averages">
            <h2 id="nutrition-trend-averages" className="sr-only">
              Window averages
            </h2>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <StatCard
                label="Avg calories"
                value={
                  loggedDays.length
                    ? `${Math.round(avgValues.calories ?? 0).toLocaleString()} kcal`
                    : "—"
                }
              />
              <StatCard
                label="Avg protein"
                value={loggedDays.length ? formatMass(avgValues.protein_g ?? 0, units) : "—"}
              />
              <StatCard
                label="Avg carbs"
                value={loggedDays.length ? formatMass(avgValues.carbs_g ?? 0, units) : "—"}
              />
              <StatCard
                label="Avg fat"
                value={loggedDays.length ? formatMass(avgValues.fat_g ?? 0, units) : "—"}
              />
            </div>
          </section>

          <section aria-labelledby="nutrition-trend-consistency">
            <h2
              id="nutrition-trend-consistency"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Consistency
            </h2>
            <Card className="mt-3 p-4">
              <p className="text-sm font-medium">
                {`Logged ${cons.loggedDays} of ${cons.totalDays} days · ${cons.withinTarget} within calorie target`}
              </p>
            </Card>
          </section>

          {low.length > 0 && (
            <section aria-labelledby="nutrition-trend-gaps">
              <h2
                id="nutrition-trend-gaps"
                className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
              >
                Where to find it
              </h2>
              <p className="mt-1 text-sm text-muted-foreground">
                Averaged over this window, from food alone — {low.length} tracked nutrient
                {low.length === 1 ? "" : "s"} fell short.
              </p>
              <div className="mt-2 flex flex-wrap gap-1.5">
                {low.map((k) => (
                  <span
                    key={k}
                    className="rounded-full border border-border px-2.5 py-1 text-xs font-semibold"
                  >
                    {NUTRIENT_LABELS[k]}
                    <span className="ml-1 font-normal text-muted-foreground">
                      {formatNutrientValue(nutrientGap(k, avgValues[k] ?? 0, targets[k]))}{" "}
                      {NUTRIENT_UNITS[k]} to go
                    </span>
                  </span>
                ))}
              </div>
              <p className="mt-2 text-[11px] text-muted-foreground">
                This archive doesn&rsquo;t carry the food catalog, so it can&rsquo;t suggest
                which foods are high in these — that lookup only works in the live app.
              </p>
            </section>
          )}
        </div>
      )}
    </div>
  );
}

/**
 * The archive's food diary against the reference upper limits it was
 * exported with — recorded FOOD only (archives never reconstruct supplement doses), one person
 * at a time, each ORIGINAL day total (never a window average), and "not assessed" until the
 * reader explicitly chooses the general-adult comparison for a known adult age. An archive
 * without a readable reference says so instead of borrowing this build's rows.
 */
function NutrientReferenceSection({ entries, complete, everyone }: {
  entries: FoodRow[];
  complete: boolean;
  everyone: boolean;
}) {
  const boot = useBoot();
  const { member, memberId, members } = useMemberScope();
  const reference = useMemo(() => archivedReference(boot), [boot]);
  const person = member ?? (members.length === 1 ? members[0] : null);
  const meta = useMemo(
    () => (reference && person && !everyone ? foodInterpretationFor(entries as FoodEvidence[], reference, complete) : null),
    [reference, person, everyone, entries, complete],
  );
  return (
    <section aria-labelledby="nutrition-reference">
      <h2 id="nutrition-reference" className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
        Reference upper limits
      </h2>
      <Card className="mt-3 space-y-2 p-4">
        {everyone || !person ? (
          <>
            <FoodNutrientReference identityKey="archive:everyone" meta={null} />
            <p className="text-sm text-muted-foreground">{NUTRIENT_COPY.chooseOnePerson}</p>
          </>
        ) : !reference ? (
          <>
            <FoodNutrientReference identityKey={`archive:${person.id}`} meta={null} />
            <p className="text-sm text-muted-foreground">{NUTRIENT_COPY.referenceUnavailable}</p>
          </>
        ) : (
          <FoodNutrientReference
            key={`archive:${memberId ?? person.id}`}
            identityKey={`archive:${person.id}`}
            meta={meta}
            subject={{ birth_date: person.birth_date ?? null, birth_year: person.birth_year ?? null }}
          />
        )}
      </Card>
    </section>
  );
}

interface Day {
  day: string;
  rows: FoodRow[];
  totals: Nutrients;
}

function DayCard({
  day,
  targets,
  units,
  open,
  onToggle,
  who,
}: {
  day: Day;
  targets: Partial<Nutrients>;
  units: NutritionUnits;
  open: boolean;
  onToggle: () => void;
  who: string | null;
}) {
  useFormatPreferences();
  const calories = Math.round(day.totals.calories ?? 0);
  const calorieTarget = targets.calories ?? 0;
  return (
    <Card className="p-4">
      <button
        type="button"
        aria-expanded={open}
        onClick={onToggle}
        className="flex w-full flex-wrap items-baseline gap-x-3 gap-y-1 text-left hover:text-primary"
      >
        <span className="font-semibold">{formatDate(day.day)}</span>
        {who && <span className="text-xs text-muted-foreground">{who}</span>}
        <span className="text-sm tabular-nums text-muted-foreground">
          {calories.toLocaleString()}
          {calorieTarget > 0 ? ` / ${Math.round(calorieTarget).toLocaleString()}` : ""} kcal
        </span>
        <span className="flex-1" />
        <span className="text-xs text-muted-foreground">
          {day.rows.length} item{day.rows.length === 1 ? "" : "s"}
        </span>
      </button>

      <div className="mt-3 grid gap-3 sm:grid-cols-3">
        <MacroBar
          label="Protein"
          value={day.totals.protein_g ?? 0}
          target={targets.protein_g ?? 0}
          color="bg-primary"
          system={units}
        />
        <MacroBar
          label="Carbs"
          value={day.totals.carbs_g ?? 0}
          target={targets.carbs_g ?? 0}
          color="bg-ochre"
          system={units}
        />
        <MacroBar
          label="Fat"
          value={day.totals.fat_g ?? 0}
          target={targets.fat_g ?? 0}
          color="bg-clay"
          system={units}
        />
      </div>

      {estimatedShareLine(estimatedShare(day.rows)) && (
        <p className="mt-2 text-[11px] text-muted-foreground">
          {estimatedShareLine(estimatedShare(day.rows))}
        </p>
      )}

      {open && <DayDetail day={day} />}
    </Card>
  );
}

/** The day's meals, in the person's own meal structure, each food with the as-eaten
 *  nutrients the archive stored. An estimated row is chipped and shows its plate. */
function DayDetail({ day }: { day: Day }) {
  const boot = useBoot();
  const slots = mealsFor(null);
  // A meal the person logged that isn't one of their slots still has to show.
  const extra = [...new Set(day.rows.map((r) => r.meal))].filter((m) => !slots.includes(m));
  return (
    <div className="mt-4 space-y-4">
      {[...slots, ...extra].map((meal) => {
        const rows = day.rows.filter((r) => r.meal === meal);
        if (rows.length === 0) return null;
        return (
          <div key={meal}>
            <h3 className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">
              {mealLabel(meal)}
            </h3>
            <div className="mt-2">
              <Table>
                <THead>
                  <TR>
                    <TH>Food</TH>
                    <TH>Serving</TH>
                    <TH align="right">Calories</TH>
                    <TH align="right">Protein</TH>
                    <TH align="right">Carbs</TH>
                    <TH align="right">Fat</TH>
                  </TR>
                </THead>
                <TBody>
                  {rows.map((row) => {
                    const eaten = asEaten(row);
                    return (
                      <TR key={row.id}>
                        <TD>
                          <span className="inline-flex items-center gap-1.5">
                            {boot?.manifest.file_policy_version === 1 && safeArchiveTarget(row.meal_photo_path, "photo") && (
                              <img
                                src={safeArchiveTarget(row.meal_photo_path, "photo")!}
                                alt={`Photo of ${row.name}`}
                                className="size-7 shrink-0 rounded object-cover"
                                onError={(e) => {
                                  e.currentTarget.style.display = "none";
                                }}
                              />
                            )}
                            <span>
                              {row.name}
                              {row.brand ? ` · ${row.brand}` : ""}
                            </span>
                            {isApprox(row.source) && (
                              <Badge
                                variant="outline"
                                aria-label={foodSourceLabel(
                                  row.source,
                                  Boolean(row.meal_photo_path),
                                )}
                              >
                                Approx
                              </Badge>
                            )}
                          </span>
                        </TD>
                        <TD className="tabular-nums">
                          {row.quantity} {row.serving_unit}
                        </TD>
                        <TD align="right" className="tabular-nums">
                          {Math.round(eaten.calories ?? 0)}
                        </TD>
                        <TD align="right" className="tabular-nums">
                          {round1(eaten.protein_g)}
                        </TD>
                        <TD align="right" className="tabular-nums">
                          {round1(eaten.carbs_g)}
                        </TD>
                        <TD align="right" className="tabular-nums">
                          {round1(eaten.fat_g)}
                        </TD>
                      </TR>
                    );
                  })}
                </TBody>
              </Table>
            </div>
          </div>
        );
      })}
    </div>
  );
}

/** The person's own targets against the reference intakes they resolve from. */
function GoalsTable({
  goal,
  targets,
}: {
  goal: NutritionGoal | undefined;
  targets: Partial<Nutrients>;
}) {
  const overrides = new Set(Object.keys(goal?.nutrient_targets ?? {}));
  const rows = ALL_NUTRIENT_KEYS.filter((key) => targets[key] != null);
  if (rows.length === 0) return null;
  return (
    <section aria-labelledby="nutrition-goals">
      <h2
        id="nutrition-goals"
        className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
      >
        Daily targets
      </h2>
      <p className="mt-1 text-sm text-muted-foreground">
        Reference intakes for this account&rsquo;s region, with anything set by hand marked as
        such.
      </p>
      <div className="mt-3">
        <Table>
          <THead>
            <TR>
              <TH>Nutrient</TH>
              <TH align="right">Target</TH>
              <TH>Source</TH>
            </TR>
          </THead>
          <TBody>
            {rows.map((key) => (
              <TR key={key}>
                <TD>{NUTRIENT_LABELS[key]}</TD>
                <TD align="right" className="tabular-nums">
                  {round1(targets[key])} {NUTRIENT_UNITS[key]}
                </TD>
                <TD>
                  {overrides.has(key) || isMacroGoal(key, goal) ? "Set by you" : "Reference intake"}
                </TD>
              </TR>
            ))}
          </TBody>
        </Table>
      </div>
    </section>
  );
}

function MealPresets({ presets }: { presets: DatasetRows["meal_presets"][] }) {
  if (presets.length === 0) return null;
  return (
    <section aria-labelledby="nutrition-presets">
      <h2
        id="nutrition-presets"
        className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
      >
        Saved meals
      </h2>
      <div className="mt-3 space-y-2">
        {presets.map((preset) => (
          <Card key={preset.id} className="p-3">
            <div className="flex flex-wrap items-baseline gap-x-3">
              <span className="font-medium">{preset.name}</span>
              <span className="text-xs text-muted-foreground">{mealLabel(preset.meal)}</span>
              <span className="text-xs tabular-nums text-muted-foreground">
                {Math.round(preset.nutrients?.calories ?? 0)} kcal
              </span>
            </div>
            {preset.items && (
              <p className="mt-1 text-sm text-muted-foreground">{preset.items}</p>
            )}
          </Card>
        ))}
      </div>
    </section>
  );
}

// --- helpers -------------------------------------------------------------------------

/**
 * One logged food as actually eaten.
 *
 * The stored payload is ALREADY scaled to the eaten amount — `FoodEntryCreate.nutrients` is
 * documented as "already × quantity", the exporter says "already scaled to the eaten amount,
 * so a day totals by plain sum", and the live app sums `e.nutrients` with no scaling. This
 * used to multiply by `quantity` a second time, inflating every archived row with a quantity
 * other than 1 (pinned by a regression test in Nutrition.test.tsx).
 */
function asEaten(row: FoodRow): Nutrients {
  return (row.nutrients ?? {}) as Nutrients;
}

/** Days newest first, each with the app's own sum of its foods. With `byPerson`, each person's
 *  day is its own entry — two people's diets are never summed into one day. */
function groupByDay(entries: FoodRow[], byPerson = false): Day[] {
  const byDay = new Map<string, FoodRow[]>();
  for (const row of entries) {
    const key = byPerson ? `${row.member_id}|${row.logged_on}` : row.logged_on;
    const list = byDay.get(key);
    if (list) list.push(row);
    else byDay.set(key, [row]);
  }
  return [...byDay.values()]
    .map((rows) => ({
      day: rows[0].logged_on,
      // The archive exports a food's position within its meal; keep that order.
      rows: [...rows].sort(
        (a, b) => `${a.meal}${a.position ?? 0}`.localeCompare(`${b.meal}${b.position ?? 0}`),
      ),
      totals: sumNutrients(rows.map(asEaten)),
    }))
    .sort((a, b) => b.day.localeCompare(a.day));
}

function isMacroGoal(key: keyof Nutrients, goal: NutritionGoal | undefined): boolean {
  if (!goal) return false;
  return (
    (key === "calories" && goal.calorie_target != null) ||
    (key === "protein_g" && goal.protein_g != null) ||
    (key === "carbs_g" && goal.carbs_g != null) ||
    (key === "fat_g" && goal.fat_g != null)
  );
}

function round1(value: number | null | undefined): string {
  return value == null ? "—" : String(Math.round(value * 10) / 10);
}
