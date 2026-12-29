import { GuardedDialog, type GuardedWrite } from "@/components/LeaveFormDialog";
import { useAuth } from "@/providers/AuthProvider";
import { isDefiniteRefusal, useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  Barcode,
  BookmarkPlus,
  Camera,
  Check,
  History,
  Plus,
  ScanLine,
  Search,
  Sparkles,
  Trash2,
  Utensils,
} from "lucide-react";
import { type ReactNode, useId, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { DecimalInput } from "@/components/DecimalInput";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Disclosure } from "@/components/ui/disclosure";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { FormError } from "@/components/ui/form-error";
import { deleteFailure, deleteLanded } from "@/lib/deleteFailure";
import { api, sessionEpoch, ApiError, MALWARE_DETECTED_MESSAGE, MALWARE_SCANNER_UNAVAILABLE_MESSAGE } from "@/lib/api";
import { SCAN_BLOCKED_ERROR, SCAN_PENDING_ERROR } from "@/lib/fileScan";
import { useOperatorFlag } from "@/lib/featureFlags";
import { POLICY_DENIED_MESSAGE } from "@/lib/targetPolicy";
import { newIdempotencyKey, useCreateKey } from "@/lib/idempotency";
import { nextCatalogParentKey } from "@/lib/catalogParent";
import {
  ALL_NUTRIENT_KEYS,
  MEALS,
  MICRONUTRIENT_KEYS,
  NUTRIENT_KEYS,
  NUTRIENT_LABELS,
  NUTRIENT_UNITS,
  ODBL_URL,
  OFF_URL,
  baseServingUnit,
  convertServing,
  formatServing,
  mealLabel,
  scaleNutrients,
  showsOffAttribution,
} from "@/lib/nutrition";
import type {
  EstimatedItem,
  FoodCatalogItem,
  FoodEntry,
  FoodSource,
  Meal,
  Nutrients,
  NutritionUnits,
} from "@/lib/types";
import { CatalogueScopeNote, CatalogueSearchNotice, useCatalogueSearch } from "@/lib/useCatalogueSearch";
import { cn, parseNumber, today as todayIso } from "@/lib/utils";

// The BarcodeDetector API isn't in the standard DOM typings yet; declare the slim
// surface we use. `window.BarcodeDetector` is absent on unsupported browsers (we
// feature-detect before touching it), so the global is optional.
interface BarcodeDetectorResult {
  rawValue: string;
}
interface BarcodeDetectorLike {
  detect(source: CanvasImageSource): Promise<BarcodeDetectorResult[]>;
}
declare global {
  interface Window {
    BarcodeDetector?: {
      new (options?: { formats?: string[] }): BarcodeDetectorLike;
      getSupportedFormats?: () => Promise<string[]>;
    };
  }
}

// Native twins: NutritionScreen.kt / NutritionDialogs.swift. Blank nutrients remain zero.
const nutrientError = (raw: string, value = parseNumber(raw)): string | undefined =>
  raw.trim() && value === null ? "Enter a number using a dot or comma."
    : value !== null && value < 0 ? "Enter zero or a positive number." : undefined;
const quantityError = (raw: string, value = parseNumber(raw)): string | undefined =>
  nutrientError(raw, value) || (raw.trim() && value !== null && value <= 0 ? "Enter a positive amount." : undefined);

/** Add a food to the diary: search the catalog (common + your custom foods), pick a
 *  serving count, or enter a one-off / custom food by hand. The picked food's per-serving
 *  nutrients are scaled by the serving count before logging. Reused by every meal section. */
export function AddFoodDialog({
  familyId,
  memberId,
  loggedOn,
  defaultMeal = "breakfast",
  lockMeal = false,
  units = "metric",
  meals = MEALS,
  trigger,
}: {
  familyId: string;
  memberId: string;
  loggedOn: string;
  defaultMeal?: Meal;
  // When true the meal is fixed to defaultMeal and the picker is hidden — used when
  // you tap "Add" on a specific meal (the meal is already chosen).
  lockMeal?: boolean;
  units?: NutritionUnits;
  // The person's meal slots (custom or default) — the meal picker lists these.
  meals?: Meal[];
  trigger?: ReactNode;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [meal, setMeal] = useState<Meal>(defaultMeal);
  const [tab, setTab] = useState("search");
  // The one-tap tabs' keys live HERE, not in the tab: Radix unmounts an inactive tab, and a
  // switch away and back between a lost response and the retry is still the same log.
  const tapKeys = useTapKeys();

  const reset = () => {
    setMeal(defaultMeal);
    tapKeys.clear();
  };

  // The last "Save to my foods" parent sent, for ONE session epoch, family and person (`scope`): its
  // key follows nextCatalogParentKey, and a confirmed one skips its POST for the same entry attempt.
  // Another scope never sees it (this dialog stays mounted across a unit or person switch).
  const parentScope = `${sessionEpoch()}|${familyId}|${memberId}`;
  const catalogParent = useRef<{ key: string; body: Parameters<typeof api.createCustomFood>[1]; scope: string;
    refused?: boolean; confirmedId?: string | null; entryKey?: string | null } | null>(null);
  const logErrorId = useId();
  const log = useFormWrite<{
    entry: Parameters<typeof api.logFood>[1];
    // "Save to my foods": the catalogue parent is its own create with its own frozen key.
    catalog?: { body: Parameters<typeof api.createCustomFood>[1]; key: string };
  }, Awaited<ReturnType<typeof api.logFood>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "food-entries" },
    send: async ({ owner, body, key }) => {
      const { catalog } = body;
      // A confirmed parent is never recreated for the same entry attempt (only the diary child's
      // answer was lost). TWIN: mobile `confirmedId` skip.
      const held = catalogParent.current;
      const confirmedHere = !!catalog && held?.key === catalog.key && !!held.confirmedId && held.entryKey === key;
      if (catalog && !confirmedHere) {
        try {
          const parent = await api.createCustomFood(owner.familyId, catalog.body, { idempotencyKey: catalog.key });
          if (catalogParent.current?.key === catalog.key) catalogParent.current = { ...catalogParent.current, confirmedId: parent.id, entryKey: key, refused: false };
        } catch (err) {
          // A definitive refusal filed nothing: the next save mints a new parent key (refused wins).
          if (err instanceof ApiError && err.status >= 400 && err.status < 500 && catalogParent.current?.key === catalog.key) {
            catalogParent.current = { ...catalogParent.current, refused: true, confirmedId: null };
          }
          throw err;
        }
      }
      return { outcome: "confirmed", result: await api.logFood(owner.familyId, body.entry, { idempotencyKey: key }) };
    },
    onAcknowledged: (_ack, snapshot) => {
      catalogParent.current = null;
      void qc.invalidateQueries({ queryKey: ["food-catalog", snapshot.owner.familyId] });
      void qc.invalidateQueries({ queryKey: ["nutrition", snapshot.owner.familyId, snapshot.body.entry.member_id], refetchType: "all" });
      toast.success("Food logged");
      setOpen(false); reset();
    },
  });
  const submitLog: OnLog = (body, _idempotencyKey, catalog) => {
    // Another session epoch, family or person never inherits a parent (nextCatalogParentKey decides
    // the rest: refused → new; confirmed → kept for this entry attempt only; identical → reused).
    const prior = catalogParent.current?.scope === parentScope ? catalogParent.current : null;
    const parent = catalog && { body: catalog, key: nextCatalogParentKey(prior, catalog, log.snapshot?.key, newIdempotencyKey) };
    // A kept key keeps its parent (and its confirmed/refused state); a new key is a new parent.
    catalogParent.current = parent ? (prior && prior.key === parent.key ? prior : { ...parent, scope: parentScope }) : prior;
    const captured = { entry: { member_id: memberId, logged_on: loggedOn, meal, ...body }, catalog: parent };
    log.correct(captured); void log.submit(captured);
  };

  // The estimate flow confirms several rows at once, so it cannot reuse `log` (which
  // optimistically prepends ONE created row and toasts in the singular).
  const logBatchErrorId = useId();
  const logBatch = useFormWrite<Parameters<typeof api.logFoodBatch>[1], Awaited<ReturnType<typeof api.logFoodBatch>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "food-entries/batch" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.logFoodBatch(owner.familyId, body, { idempotencyKey: key }) }),
    onAcknowledged: (ack, snapshot) => {
      if (ack.outcome !== "confirmed") return;
      const created = ack.result, submitted = snapshot.body;
      const familyId = snapshot.owner.familyId;
      // A replay has no rows. Refresh the submitted person/day, never a changed selector.
      const queryKey = ["nutrition", familyId, submitted.member_id];
      const queries = {
        queryKey,
        predicate: ({ queryKey: key }: { queryKey: readonly unknown[] }) => {
          if (key[3] === "day") return key[4] === submitted.logged_on;
          const start = key[key[3] === "recents" ? 4 : 3];
          const end = key[key[3] === "recents" ? 5 : 4];
          return typeof submitted.logged_on === "string" && typeof start === "string" &&
            typeof end === "string" && start <= submitted.logged_on && end >= submitted.logged_on;
        },
      };
      if (Array.isArray(created)) {
        qc.setQueriesData<FoodEntry[]>(queries, (old) =>
          old ? [...created as FoodEntry[], ...old] : old,
        );
      }
      void qc.invalidateQueries({
        queryKey,
        refetchType: "all",
      });
      toast.success(!Array.isArray(created) || created.length === 1 ? "Food logged" : `${created.length} foods logged`);
      setOpen(false);
      reset();
    },
  });

  return <SearchTab active={open}
              familyId={familyId}
              units={units}
              pending={log.editsLocked}
              busy={log.busy}
              onLog={submitLog}
            renderContent={(searchTabContent) => <RecentsTab active={open}
              familyId={familyId}
              memberId={memberId}
              units={units}
              pending={log.editsLocked}
              keyFor={tapKeys.keyFor}
              onLog={submitLog}
            renderContent={(recentsTabContent) => <CustomTab
              familyId={familyId}
              units={units}
              pending={log.editsLocked}
              busy={log.busy}
              onLog={submitLog}
            renderContent={(customTabContent) => <EstimateTab active={open}
              familyId={familyId}
              memberId={memberId}
              loggedOn={loggedOn}
              meal={meal}
              units={units}
              pending={logBatch.editsLocked}
              busy={logBatch.busy}
              onConfirm={(body) => { logBatch.correct(body); void logBatch.submit(body); }}
            renderContent={(estimateTabContent) => <SavedMealsTab active={open}
              familyId={familyId}
              memberId={memberId}
              loggedOn={loggedOn}
              meal={meal}
              lockMeal={lockMeal}
              keyFor={tapKeys.keyFor}
              onLogged={() => {
                setOpen(false);
                reset();
              }}
            renderContent={(savedMealsTabContent, savedMealWrites) => (
    <GuardedDialog
      open={open}
      writes={[log, logBatch, ...savedMealWrites]}
      onOpenChange={(o) => {
        setOpen(o);
        if (o && !log.snapshot && !logBatch.snapshot) reset();
      }}
    >
      <DialogTrigger asChild>
        {trigger ?? (
          <Button>
            <Plus /> Add food
          </Button>
        )}
      </DialogTrigger>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>{lockMeal ? `Add to ${mealLabel(defaultMeal)}` : "Add food"}</DialogTitle>
          <DialogDescription>Search common foods or enter your own. Logged details are encrypted.</DialogDescription>
        </DialogHeader>

        {!lockMeal && (
          <div className="mt-3">
            <Field label="Meal" htmlFor="af-meal">
              <Select disabled={log.editsLocked || logBatch.editsLocked} id="af-meal" value={meal} onChange={(e) => setMeal(e.target.value as Meal)}>
                {meals.map((m) => (
                  <option key={m} value={m}>
                    {mealLabel(m)}
                  </option>
                ))}
              </Select>
            </Field>
          </div>
        )}

        <Tabs value={tab} onValueChange={setTab} className="mt-4">
          <TabsList className="grid w-full grid-cols-5">
            <TabsTrigger value="search">
              <Search className="size-4" /> Search
            </TabsTrigger>
            <TabsTrigger value="recents">
              <History className="size-4" /> Recents
            </TabsTrigger>
            <TabsTrigger value="custom">
              <Utensils className="size-4" /> Custom
            </TabsTrigger>
            <TabsTrigger value="saved">
              <BookmarkPlus className="size-4" /> Saved
            </TabsTrigger>
            <TabsTrigger value="estimate">
              <Sparkles className="size-4" /> Estimate
            </TabsTrigger>
          </TabsList>
          <TabsContent value="search">
            {searchTabContent}
          </TabsContent>
          <TabsContent value="recents">
            {recentsTabContent}
          </TabsContent>
          <TabsContent value="custom">
            {customTabContent}
          </TabsContent>
          <TabsContent value="estimate">
            {estimateTabContent}
          </TabsContent>
          <TabsContent value="saved">
            {savedMealsTabContent}
          </TabsContent>
        </Tabs>
        <FormWriteError id={logErrorId} write={log} onRetry={log.retry} onStartNewAfterReview={log.startNewAfterReview} />
        <FormWriteError id={logBatchErrorId} write={logBatch} onRetry={logBatch.retry} onStartNewAfterReview={logBatch.startNewAfterReview} />
      </DialogContent>
    </GuardedDialog>
  )} />} />} />} />} />;
}

type LogBody = {
  name: string;
  brand: string | null;
  quantity: number;
  serving_unit: string;
  nutrients: Nutrients;
  // Which tab produced this row. The server cannot infer it — every tab posts an identical
  // body — so it is sent and only re-validated server-side.
  source?: FoodSource;
  confidence?: number | null;
};

/** How a tab hands a log to the dialog: the row, and the tab's idempotency key for it. A form
 *  tab (Search, Custom) owns its key, so it lives exactly as long as the fields it was minted
 *  for — a tab's content unmounts when you switch away, and a key outliving its fields would
 *  replay the first food for a different second one. */
type OnLog = (b: LogBody, idempotencyKey: string, catalog?: Parameters<typeof api.createCustomFood>[1]) => void;

/** One key per one-tap target (a recent food, a saved meal): tapping the same one again after a
 *  failure is the same log, another one is another. Unlike a form's fields, the target
 *  survives its tab unmounting, so the dialog holds these; `clear` drops them with the dialog's
 *  other state (on success, and on every open) so a key never follows a row onto another day. */
function useTapKeys(): { keyFor: (target: string) => string; clear: () => void } {
  const keys = useRef(new Map<string, string>());
  return useMemo(
    () => ({
      keyFor: (target) => {
        let key = keys.current.get(target);
        if (!key) keys.current.set(target, (key = newIdempotencyKey()));
        return key;
      },
      clear: () => keys.current.clear(),
    }),
    [],
  );
}

/** `iso` shifted back `n` days (YYYY-MM-DD), for the recents fetch window. */
function isoDaysBefore(iso: string, n: number): string {
  const d = new Date(`${iso}T00:00:00`);
  d.setDate(d.getDate() - n);
  const pad = (x: number) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** Recently-logged foods for this member — re-log a usual food (same portion + nutrients)
 *  in one tap. Deduped to the most recent entry per food (name + brand), newest first. */
function RecentsTab({
  familyId,
  memberId,
  units,
  pending,
  keyFor,
  onLog,
  renderContent,
  active,
}: {
  familyId: string;
  memberId: string;
  units: NutritionUnits;
  pending: boolean;
  keyFor: (target: string) => string;
  onLog: OnLog;
  renderContent: (content: ReactNode) => ReactNode;
  active: boolean;
}) {
  const end = todayIso();
  const start = isoDaysBefore(end, 60);
  const entries = useQuery({
    queryKey: ["nutrition", familyId, memberId, "recents", start, end],
    // Recent foods: the newest page is enough to suggest from.
    queryFn: ({ signal }) => api.listFoodEntries(familyId, memberId, start, end, { signal }),
    enabled: active && !!familyId && !!memberId,
  });

  // Newest first, one row per unique food (name + brand) — the most recent portion wins.
  const recents = useMemo(() => {
    const seen = new Set<string>();
    const out: FoodEntry[] = [];
    const sorted = [...(entries.data?.items ?? [])].sort((a, b) => b.logged_on.localeCompare(a.logged_on));
    for (const e of sorted) {
      const key = `${e.name.trim().toLowerCase()}|${(e.brand ?? "").trim().toLowerCase()}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(e);
    }
    return out;
  }, [entries.data]);

  return renderContent((
    <div className="mt-3 space-y-3">
      <div className="max-h-72 space-y-1 overflow-y-auto">
        {entries.isLoading ? (
          <p className="py-6 text-center text-sm text-muted-foreground">Loading…</p>
        ) : recents.length === 0 ? (
          <p className="py-6 text-center text-sm text-muted-foreground">
            Nothing logged recently. Foods you log will show up here for quick re-adding.
          </p>
        ) : (
          recents.map((e) => (
            <button
              key={e.id}
              type="button"
              disabled={pending}
              onClick={() =>
                onLog(
                  {
                    name: e.name,
                    brand: e.brand,
                    quantity: e.quantity,
                    serving_unit: e.serving_unit,
                    nutrients: e.nutrients,
                    // Inherit the original's provenance (but never its photo — different plate).
                    source: e.source ?? "manual",
                    confidence: e.confidence ?? null,
                  },
                  keyFor(`recent:${e.id}`),
                )
              }
              className="flex w-full items-center justify-between gap-2 rounded-md border bg-card px-3 py-2 text-left transition-colors hover:bg-muted disabled:opacity-60"
            >
              <div className="min-w-0">
                <p className="truncate text-sm font-medium">{e.name}</p>
                <p className="truncate text-xs text-muted-foreground">
                  {e.brand ? `${e.brand} · ` : ""}
                  {formatServing(e.quantity, e.serving_unit, units)}
                </p>
              </div>
              <span className="shrink-0 text-sm font-semibold tabular-nums">
                {Math.round(e.nutrients.calories)} kcal
              </span>
            </button>
          ))
        )}
      </div>
    </div>
  ));
}

function SearchTab({
  familyId,
  units,
  pending,
  busy = pending,
  onLog,
  renderContent,
  active,
}: {
  familyId: string;
  units: NutritionUnits;
  /** Locked: an attempt is in flight OR unresolved. `busy` (in flight only) draws the spinner. */
  pending: boolean;
  busy?: boolean;
  onLog: OnLog;
  renderContent: (content: ReactNode) => ReactNode;
  active: boolean;
}) {
  const [q, setQ] = useState("");
  const [selected, setSelected] = useState<FoodCatalogItem | null>(null);
  // One key per picked food (its amount fields are re-seeded with it).
  const logKey = useCreateKey();
  const [qty, setQty] = useState("1");
  // "serving" = a count of servings; "measure" = an amount in the food's own unit
  // (g/ml/oz…) so you can log e.g. 150 g instead of 1.5 servings.
  const [amountUnit, setAmountUnit] = useState<"serving" | "measure">("serving");

  // Debounced, and the previous results stay on screen while the next batch loads — together
  // these stop the list flickering between "Searching…" and results as you type.
  const results = useCatalogueSearch({
    queryKey: ["food-catalog", familyId],
    query: q,
    search: (text, signal) => api.searchFoodCatalog(familyId, text, signal),
    enabled: active && !!familyId,
  });

  const amount = parseNumber(qty);

  // Picking a barcode result reuses the exact selected-food flow as a search hit.
  // A barcode hit is fed through the SAME selected-food flow as a catalog tap, so without
  // this the two are indistinguishable and every scan would be logged as "catalog".
  const [pickedVia, setPickedVia] = useState<FoodSource>("catalog");
  const selectFood = (item: FoodCatalogItem, via: FoodSource = "catalog") => {
    setSelected(item);
    setPickedVia(via);
    setQty("1");
    setAmountUnit("serving");
    logKey.reset();
  };

  if (selected) {
    // One serving is `measure.value measure.unit` (shown in the user's unit system).
    // In "measure" mode the entered amount is in measure.unit; the per-serving
    // multiplier is amount / one-serving-size.
    const measure = convertServing(selected.serving_qty, selected.serving_unit, units);
    const hasMeasure = measure.unit !== "serving" && measure.value > 0;
    const multiplier =
      amount === null ? null : amountUnit === "measure" && hasMeasure ? amount / measure.value : amount;
    const scaled = multiplier === null ? null : scaleNutrients(selected, multiplier);
    return renderContent((
      <div className="mt-3 space-y-3">
        <button
          type="button"
          className="text-xs text-muted-foreground hover:text-foreground"
          onClick={() => setSelected(null)}
        >
          ← Back to search
        </button>
        <div>
          <p className="text-sm font-medium">{selected.name}</p>
          {selected.brand && <p className="text-xs text-muted-foreground">{selected.brand}</p>}
          <p className="text-xs text-muted-foreground">
            Per serving: {formatServing(selected.serving_qty, selected.serving_unit, units)} ·{" "}
            {Math.round(selected.calories)} kcal
          </p>
          {showsOffAttribution([selected]) && <OffAttribution />}
        </div>
        <div className="flex items-start gap-2">
          <DecimalInput
            id="af-qty" label="Amount" value={qty} onChange={setQty}
            error={quantityError(qty, amount)}
            // eslint-disable-next-line jsx-a11y/no-autofocus
            autoFocus
          />
          {hasMeasure && (
            <Select className="mt-6 w-32 shrink-0" aria-label="Amount unit" value={amountUnit}
              onChange={(e) => setAmountUnit(e.target.value as "serving" | "measure")}>
              <option value="serving">{amount === 1 ? "serving" : "servings"}</option>
              <option value="measure">{measure.unit}</option>
            </Select>
          )}
        </div>
        {scaled && !quantityError(qty, amount) && <NutrientSummary n={scaled} />}
        <Button
          className="w-full"
          disabled={pending || amount === null || amount <= 0}
          onClick={() =>
            amount !== null && amount > 0 && scaled && onLog(
              {
                name: selected.name,
                brand: selected.brand,
                quantity: amount,
                serving_unit: amountUnit === "measure" ? measure.unit : "serving",
                nutrients: scaled,
                source: pickedVia,
              },
              logKey.get(),
            )
          }
        >
          {busy && <Spinner className="size-4 text-primary-foreground" />}
          Add to diary
        </Button>
      </div>
    ));
  }

  return renderContent((
    <div className="mt-3 space-y-3">
      <BarcodeLookup familyId={familyId} onFound={(item) => selectFood(item, "barcode")} />
      <Input
        placeholder="Search foods (e.g. banana, chicken)…"
        value={q}
        onChange={(e) => setQ(e.target.value)}
        // eslint-disable-next-line jsx-a11y/no-autofocus
        autoFocus
      />
      <div className="max-h-72 space-y-1 overflow-y-auto">
        <CatalogueSearchNotice search={results} />
        {/* "No matches" only from an ANSWER: a catalogue it could not reach has said nothing. */}
        {results.answeredNothing ? (
          <p className="py-6 text-center text-sm text-muted-foreground">
            No matches. Try the Custom tab to enter it by hand.
          </p>
        ) : (
          results.items.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => {
                selectFood(item);
              }}
              className="flex w-full items-center justify-between gap-2 rounded-md border bg-card px-3 py-2 text-left transition-colors hover:bg-muted"
            >
              <div className="min-w-0">
                <p className="truncate text-sm font-medium">{item.name}</p>
                <p className="truncate text-xs text-muted-foreground">
                  {item.brand ? `${item.brand} · ` : ""}
                  {formatServing(item.serving_qty, item.serving_unit, units)}
                  {item.is_custom ? " · yours" : ""}
                </p>
              </div>
              <span className="shrink-0 text-sm font-semibold tabular-nums">
                {Math.round(item.calories)} kcal
              </span>
            </button>
          ))
        )}
        <CatalogueScopeNote search={results} />
      </div>
      {showsOffAttribution(results.items) && <OffAttribution />}
    </div>
  ));
}

/** The ODbL credit for Open Food Facts products (`OFF_ATTRIBUTION`, spelled out with links). */
function OffAttribution() {
  const link = "underline underline-offset-2 hover:text-foreground";
  return (
    <p className="text-[11px] text-muted-foreground">
      Product data from{" "}
      <a href={OFF_URL} target="_blank" rel="noopener noreferrer" className={link}>
        Open Food Facts
      </a>{" "}
      (
      <a href={ODBL_URL} target="_blank" rel="noopener noreferrer" className={link}>
        ODbL
      </a>
      )
    </p>
  );
}

// A handle to whatever scanner is running, so `stopScan` can tear it down uniformly:
// the BarcodeDetector path stops via RAF + stream tracks; the ZXing path returns its
// own controls with a `.stop()`.
interface ScanControls {
  stop: () => void;
}

/** Barcode → food prefill. A small text input does a local catalog lookup; a Scan button
 *  opens the camera (when getUserMedia is available). Two decode paths share one UI:
 *  the native BarcodeDetector API as the fast path (Chrome/Android), falling back to a
 *  lazily-imported ZXing reader (@zxing/browser) on Firefox/Safari — kept out of the main
 *  bundle via dynamic import(), like mammoth/dicom. On a hit we hand the food to
 *  `onFound`, which reuses the normal selected-food flow; a miss (404) shows a friendly
 *  nudge toward search / custom entry. No external network call — lookup is served from
 *  the local catalog. */
function BarcodeLookup({
  familyId,
  onFound,
}: {
  familyId: string;
  onFound: (item: FoodCatalogItem) => void;
}) {
  const [code, setCode] = useState("");
  const [notFound, setNotFound] = useState(false);
  const [scanning, setScanning] = useState(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const rafRef = useRef<number | null>(null);
  const controlsRef = useRef<ScanControls | null>(null);

  // Scanning needs only a camera; the decoder is chosen at start (native, else ZXing).
  const scanSupported =
    typeof window !== "undefined" && !!navigator.mediaDevices?.getUserMedia;
  const hasNativeDetector = typeof window !== "undefined" && !!window.BarcodeDetector;

  const lookup = useMutation({
    mutationFn: (barcode: string) => api.foodBarcode(familyId, barcode),
    onSuccess: (item) => {
      setNotFound(false);
      onFound(item);
    },
    onError: (err) => {
      if (err instanceof ApiError && err.status === 404) setNotFound(true);
      else toast.error(err instanceof ApiError ? err.message : "Barcode lookup failed.");
    },
  });

  const submit = () => {
    const c = code.trim();
    if (!c) return;
    setNotFound(false);
    lookup.mutate(c);
  };

  const stopScan = () => {
    if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
    rafRef.current = null;
    controlsRef.current?.stop();
    controlsRef.current = null;
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    setScanning(false);
  };

  // Common handler for either decoder once it reads a barcode.
  const onDecoded = (hit: string) => {
    setCode(hit);
    stopScan();
    setNotFound(false);
    lookup.mutate(hit);
  };

  // Fast path: the native BarcodeDetector polled over a RAF loop on our own stream.
  const startNative = async (video: HTMLVideoElement, stream: MediaStream) => {
    const detector = new window.BarcodeDetector!({
      formats: ["ean_13", "ean_8", "upc_a", "upc_e", "code_128"],
    });
    video.srcObject = stream;
    await video.play();
    const tick = async () => {
      if (!streamRef.current) return;
      try {
        const found = await detector.detect(video);
        const hit = found[0]?.rawValue;
        if (hit) {
          onDecoded(hit);
          return;
        }
      } catch {
        /* transient detect error — keep scanning */
      }
      rafRef.current = requestAnimationFrame(() => void tick());
    };
    rafRef.current = requestAnimationFrame(() => void tick());
  };

  // Fallback: ZXing, lazily imported so its decoder stays out of the main bundle. It
  // drives the <video> itself from the same stream and calls back on each decode.
  const startZxing = async (video: HTMLVideoElement, stream: MediaStream) => {
    const { BrowserMultiFormatReader } = await import("@zxing/browser");
    if (!streamRef.current) return; // stopped while the chunk loaded
    const reader = new BrowserMultiFormatReader();
    const controls = await reader.decodeFromStream(stream, video, (result) => {
      const hit = result?.getText();
      if (hit) onDecoded(hit);
    });
    controlsRef.current = { stop: () => controls.stop() };
  };

  const startScan = async () => {
    if (!navigator.mediaDevices?.getUserMedia) return;
    setNotFound(false);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "environment" },
      });
      streamRef.current = stream;
      setScanning(true);
      const video = videoRef.current;
      if (!video) return;
      if (hasNativeDetector) await startNative(video, stream);
      else await startZxing(video, stream);
    } catch {
      stopScan();
      toast.error("Could not access the camera.");
    }
  };

  // Tear the camera/decoder down if the component unmounts mid-scan (dialog closed).
  useEffect(() => {
    return () => {
      if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
      controlsRef.current?.stop();
      streamRef.current?.getTracks().forEach((t) => t.stop());
    };
  }, []);

  return (
    <div className="space-y-2 rounded-md border bg-muted p-3">
      <div className="flex flex-wrap items-end gap-2">
        <div className="min-w-0 flex-1 basis-40">
          <Field label="Barcode" htmlFor="af-barcode">
            <Input
              id="af-barcode"
              inputMode="numeric"
              placeholder="Scan or type a barcode"
              value={code}
              onChange={(e) => {
                setCode(e.target.value);
                setNotFound(false);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  submit();
                }
              }}
            />
          </Field>
        </div>
        <Button type="button" variant="outline" disabled={!code.trim() || lookup.isPending} onClick={submit}>
          {lookup.isPending ? <Spinner className="size-4" /> : <Barcode className="size-4" />}
          Look up
        </Button>
        {scanSupported &&
          (scanning ? (
            <Button type="button" variant="outline" onClick={stopScan}>
              Stop
            </Button>
          ) : (
            <Button type="button" variant="outline" onClick={startScan}>
              <ScanLine className="size-4" /> Scan
            </Button>
          ))}
      </div>
      {scanning && (
        // Live camera preview — no audio/spoken content to caption; an empty captions track
        // satisfies the a11y "video needs captions" rule for a decorative live feed.
        <video
          ref={videoRef}
          className="w-full rounded-md"
          muted
          playsInline
          aria-label="Camera preview for scanning a barcode"
        >
          <track kind="captions" />
        </video>
      )}
      {notFound && (
        <p className="text-xs text-ochre">
          Not found in the catalog — try Search above, or add it as a custom food.
        </p>
      )}
    </div>
  );
}

function CustomTab({
  units,
  pending,
  busy = pending,
  onLog,
  renderContent,
}: {
  familyId: string;
  units: NutritionUnits;
  pending: boolean;
  busy?: boolean;
  onLog: OnLog;
  renderContent: (content: ReactNode) => ReactNode;
}) {
  // One key per custom form, living exactly as long as these fields.
  const logKey = useCreateKey();
  const [name, setName] = useState("");
  const [brand, setBrand] = useState("");
  // Default the unit of measure to the system base (g metric / oz imperial); editable.
  const [unit, setUnit] = useState(() => baseServingUnit(units));
  const [qty, setQty] = useState("1");
  const [vals, setVals] = useState<Record<keyof Nutrients, string>>(
    () =>
      Object.fromEntries(ALL_NUTRIENT_KEYS.map((k) => [k, ""])) as Record<keyof Nutrients, string>,
  );
  const [saveToFoods, setSaveToFoods] = useState(false);

  const parsed = Object.fromEntries(ALL_NUTRIENT_KEYS.map((k) => [k, vals[k].trim() ? parseNumber(vals[k]) : 0]));
  const invalidNutrients = ALL_NUTRIENT_KEYS.some((k) => nutrientError(vals[k], parsed[k]));
  const perServing = invalidNutrients ? null : parsed as Nutrients;
  const quantity = parseNumber(qty);
  const scaled = perServing && quantity !== null && quantity > 0 ? scaleNutrients(perServing, quantity) : null;

  const submit = async () => {
    if (!name.trim() || !perServing || !scaled || quantity === null || quantity <= 0 || pending) return;
    const body: LogBody = {
      name: name.trim(), brand: brand.trim() || null, quantity,
      serving_unit: unit.trim() || "serving", nutrients: scaled, source: "manual",
    };
    const key = logKey.get();
    onLog(body, key, saveToFoods ? {
      name: body.name, brand: body.brand, serving_qty: 1, serving_unit: body.serving_unit, ...perServing,
    } : undefined);
  };

  return renderContent((
    <fieldset className="mt-3 space-y-3" disabled={pending}>
      <Field label="Food name" htmlFor="cf-name">
        <Input id="cf-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Mum's lasagne" />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Brand (optional)" htmlFor="cf-brand">
          <Input id="cf-brand" value={brand} onChange={(e) => setBrand(e.target.value)} />
        </Field>
        <Field label="Serving unit" htmlFor="cf-unit">
          <Input id="cf-unit" value={unit} onChange={(e) => setUnit(e.target.value)} placeholder="serving" />
        </Field>
      </div>
      <p className="text-xs text-muted-foreground">Enter nutrients per one serving.</p>
      <div className="grid grid-cols-2 gap-2">
        {NUTRIENT_KEYS.map((k) => (
          <DecimalInput key={k} id={`cf-${k}`} label={`${NUTRIENT_LABELS[k]} (${NUTRIENT_UNITS[k]})`}
              value={vals[k]} onChange={(raw) => setVals((p) => ({ ...p, [k]: raw }))}
              error={nutrientError(vals[k], parsed[k])} />
        ))}
      </div>
      <Disclosure label="Micronutrients (optional)">
        <div className="grid grid-cols-2 gap-2">
          {MICRONUTRIENT_KEYS.map((k) => (
            <DecimalInput key={k} id={`cf-${k}`} label={`${NUTRIENT_LABELS[k]} (${NUTRIENT_UNITS[k]})`}
              value={vals[k]} onChange={(raw) => setVals((p) => ({ ...p, [k]: raw }))}
              error={nutrientError(vals[k], parsed[k])} />
          ))}
        </div>
      </Disclosure>
      <DecimalInput label="Number of servings eaten" id="cf-qty" value={qty} onChange={setQty}
        error={quantityError(qty, quantity)} />
      {scaled && <NutrientSummary n={scaled} />}
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={saveToFoods} onChange={(e) => setSaveToFoods(e.target.checked)} />
        Save to my foods for next time
      </label>
      <Button className="w-full" disabled={pending || !name.trim() || !scaled} onClick={submit}>
        {busy && <Spinner className="size-4 text-primary-foreground" />}
        Add to diary
      </Button>
    </fieldset>
  ));
}

/** Saved meals (presets): a name + defined macros you can re-log to the diary in one tap.
 *  Lists the family's presets with a per-row Log/delete, plus a mini-form to save a new one.
 *  Logging goes straight through `logMealPreset` (the backend creates the FoodEntry), then
 *  invalidates the same nutrition diary query the food-logging path uses + the presets list. */
function SavedMealsTab({
  familyId,
  memberId,
  loggedOn,
  meal,
  lockMeal,
  onLogged,
  renderContent,
  active,
}: {
  familyId: string;
  memberId: string;
  loggedOn: string;
  meal: Meal;
  lockMeal: boolean;
  keyFor: (target: string) => string;
  onLogged: () => void;
  renderContent: (content: ReactNode, writes: GuardedWrite[]) => ReactNode;
  active: boolean;
}) {
  const qc = useQueryClient();
  const [creating, setCreating] = useState(false);

  const presets = useQuery({
    queryKey: ["meal-presets", familyId],
    queryFn: () => api.listMealPresets(familyId),
    enabled: active && !!familyId,
  });

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["meal-presets", familyId] });
    qc.invalidateQueries({ queryKey: ["nutrition", familyId, memberId] });
  };

  const logPresetErrorId = useId();
  // One retained attempt PER saved meal AND logged day (the meal's own endpoint; the day it is
  // logged into): the hook's owner follows the meal last tapped, so switching meals parks the other
  // meal's unresolved attempt — same key — and tapping that meal again brings it back. A tap on
  // another meal (or another day) is never swallowed by, nor folded into, an earlier attempt.
  // TWIN: Android NutritionScreen presetLogFor (memory per person + day) / iOS NutritionScreen
  // presetLogSubmit (store row = day).
  type PresetLog = { payload: Parameters<typeof api.logMealPreset>[2]; target: string };
  const [presetTarget, setPresetTarget] = useState<string | null>(null);
  const tappedMeals = useRef(new Set<string>());
  const [queuedPresetLog, setQueuedPresetLog] = useState<PresetLog | null>(null);
  const logEndpoint = (id: string | null) => `meal-presets/${id ?? ""}/log/${loggedOn}`;
  const logPreset = useFormWrite<PresetLog, Awaited<ReturnType<typeof api.logMealPreset>>>({
 owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: logEndpoint(presetTarget) },
 send: async ({owner, body, key}) => ({outcome:"confirmed",result:await api.logMealPreset(owner.familyId, body.target, body.payload, {idempotencyKey:key})}),
 onAcknowledged: () => {
      invalidate();
      toast.success("Meal logged");
      onLogged();
    },
});

  const remove = useMutation({
    mutationFn: (id: string) => api.deleteMealPreset(familyId, id),
    onSuccess: () => toast.success("Saved meal deleted"),
    onSettled: (_done, error) => { if (deleteLanded(error)) void qc.invalidateQueries({ queryKey: ["meal-presets", familyId] }); },
  });

  function sendPresetLog(captured: PresetLog) {
 logPreset.correct(captured); void logPreset.submit(captured);
 }
  function submitLogPreset(id: string) {
 const captured: PresetLog = {payload:{ member_id: memberId, logged_on: loggedOn, meal }, target:id};
 // Another meal first becomes the hook's owner (parking this meal's attempt), then sends.
 if (id === presetTarget) sendPresetLog(captured); else { if (presetTarget) tappedMeals.current.add(presetTarget); setPresetTarget(id); setQueuedPresetLog(captured); }
 }
  useEffect(() => {
    if (!queuedPresetLog || queuedPresetLog.target !== presetTarget) return;
    setQueuedPresetLog(null);
    // The meal's own keyed submit: a fresh meal sends under a new key; a returning meal whose
    // attempt is unknown sends nothing (it shows that attempt and its Retry); a correctable refusal
    // resends the corrected body under the SAME key. Never a second key for one attempt.
    sendPresetLog(queuedPresetLog);
  });

  // Another meal's log that still waits for its answer counts too when the form closes.
  const logWrites: GuardedWrite[] = [logPreset, ...[...tappedMeals.current]
    .filter((id) => id !== presetTarget && logPreset.waitsUnconfirmed({ endpoint: logEndpoint(id) }))
    .map((id) => ({ busy: false, unconfirmed: true, reveal: () => { setCreating(false); setPresetTarget(id); } }))];

  return <SaveMealForm
        defaultMeal={meal}
        lockMeal={lockMeal}
        pending={false}
        familyId={familyId}
        onCancel={() => setCreating(false)}
        onSaved={() => {
          qc.invalidateQueries({ queryKey: ["meal-presets", familyId] });
          setCreating(false);
        }}
      renderContent={(content, saveWrites) => renderContent(creating ? content : (
    <div className="mt-3 space-y-3">
      <FormWriteError id={logPresetErrorId} write={logPreset} onRetry={logPreset.retry} onStartNewAfterReview={logPreset.startNewAfterReview} />
      {/* Only while the meal it is about is still listed. */}
      {presets.data?.some((p) => p.id === remove.variables) && (
        <FormError message={deleteFailure(remove.error, "Could not delete the saved meal. Try again.")} />
      )}
      <Button disabled={logPreset.editsLocked} variant="outline" size="sm" className="w-full" onClick={() => setCreating(true)}>
        <BookmarkPlus className="size-4" /> Save a new meal
      </Button>
      <div className="max-h-72 space-y-1 overflow-y-auto">
        {presets.isLoading ? (
          <p className="py-6 text-center text-sm text-muted-foreground">Loading…</p>
        ) : (presets.data?.length ?? 0) === 0 ? (
          <p className="py-6 text-center text-sm text-muted-foreground">
            No saved meals yet. Save one to re-log it in a tap.
          </p>
        ) : (
          presets.data!.map((p) => (
            <div
              key={p.id}
              className="flex items-center justify-between gap-2 rounded-md border bg-card px-3 py-2"
            >
              <div className="min-w-0">
                <p className="truncate text-sm font-medium">{p.name}</p>
                <p className="truncate text-xs text-muted-foreground">
                  {Math.round(p.nutrients.calories)} kcal · {Math.round(p.nutrients.protein_g)}P /{" "}
                  {Math.round(p.nutrients.carbs_g)}C / {Math.round(p.nutrients.fat_g)}F
                  {p.items ? ` · ${p.items}` : ""}
                </p>
              </div>
              <div className="flex shrink-0 items-center gap-1">
                <Button
                  size="sm"
                  // Only this meal's own unresolved attempt (or any send in flight) locks its Log.
                  disabled={logPreset.busy || queuedPresetLog !== null || (logPreset.editsLocked && presetTarget === p.id)}
                  onClick={() => submitLogPreset(p.id)}
                >
                  {logPreset.busy && presetTarget === p.id ? (
                    <Spinner className="size-4 text-primary-foreground" />
                  ) : (
                    <Plus className="size-4" />
                  )}
                  Log
                </Button>
                <Button
                  size="icon"
                  variant="ghost"
                  aria-label={`Delete ${p.name}`}
                  disabled={remove.isPending}
                  onClick={() => remove.mutate(p.id)}
                >
                  <Trash2 className="size-4 text-muted-foreground" />
                </Button>
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  ), creating ? [...logWrites, ...saveWrites] : logWrites)} />;
}

/** Mini-form to save a new meal preset: name, optional "what's in it", a meal selector
 *  (hidden when the dialog locks the meal), and macro inputs (calories/protein/carbs/fat
 *  up front, the rest collapsed under Advanced). */
function SaveMealForm({
  familyId,
  defaultMeal,
  lockMeal,
  pending,
  onCancel,
  onSaved,
  renderContent,
}: {
  familyId: string;
  defaultMeal: Meal;
  lockMeal: boolean;
  pending: boolean;
  onCancel: () => void;
  onSaved: () => void;
  renderContent: (content: ReactNode, writes: GuardedWrite[]) => ReactNode;
}) {
  const [name, setName] = useState("");
  const [items, setItems] = useState("");
  const [meal, setMeal] = useState<Meal>(defaultMeal);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [vals, setVals] = useState<Record<keyof Nutrients, string>>(
    () => Object.fromEntries(NUTRIENT_KEYS.map((k) => [k, ""])) as Record<keyof Nutrients, string>,
  );

  // Calories/protein/carbs/fat up front; the rest tucked behind "Advanced".
  const primaryKeys: (keyof Nutrients)[] = ["calories", "protein_g", "carbs_g", "fat_g"];
  const advancedKeys = NUTRIENT_KEYS.filter((k) => !primaryKeys.includes(k));

  const parsed = Object.fromEntries(NUTRIENT_KEYS.map((k) => [k, vals[k].trim() ? parseNumber(vals[k]) : 0]));
  const invalidNutrients = NUTRIENT_KEYS.some((k) => nutrientError(vals[k], parsed[k]));
  const nutrients = invalidNutrients ? null : parsed as Nutrients;

  const saveErrorId = useId();
  const save = useFormWrite<{ payload: Parameters<typeof api.createMealPreset>[1] }, Awaited<ReturnType<typeof api.createMealPreset>>>({
 owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: "", endpoint: "createMealPreset" },
 send: async ({owner, body, key}) => ({outcome:"confirmed",result:await api.createMealPreset(owner.familyId, body.payload, {idempotencyKey:key})}),
 onAcknowledged: () => {
      toast.success("Meal saved");
      onSaved();
    },
});

  function submitSave(body: Parameters<typeof api.createMealPreset>[1]) {
 const captured: { payload: Parameters<typeof api.createMealPreset>[1] } = {payload:body};
 save.correct(captured); void save.submit(captured);
 }

  const renderField = (k: keyof Nutrients) => (
    <DecimalInput key={k} id={`mp-${k}`} label={`${NUTRIENT_LABELS[k]} (${NUTRIENT_UNITS[k]})`}
      value={vals[k]} onChange={(raw) => setVals((p) => ({ ...p, [k]: raw }))}
      error={nutrientError(vals[k], parsed[k])} />
  );

  return renderContent((
    <div className="mt-3 space-y-3">
    <fieldset disabled={save.editsLocked} aria-describedby={saveErrorId} className="space-y-3">
      <button
        type="button"
        className="text-xs text-muted-foreground hover:text-foreground"
        onClick={onCancel}
      >
        ← Back to saved meals
      </button>
      <Field label="Meal name" htmlFor="mp-name">
        <Input
          id="mp-name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="e.g. My usual breakfast"
        />
      </Field>
      <Field label="What's in it (optional)" htmlFor="mp-items">
        <Input
          id="mp-items"
          value={items}
          onChange={(e) => setItems(e.target.value)}
          placeholder="e.g. Oats, banana, peanut butter"
        />
      </Field>
      {!lockMeal && (
        <Field label="Default meal" htmlFor="mp-meal">
          <Select id="mp-meal" value={meal} onChange={(e) => setMeal(e.target.value as Meal)}>
            {MEALS.map((m) => (
              <option key={m} value={m}>
                {mealLabel(m)}
              </option>
            ))}
          </Select>
        </Field>
      )}
      <p className="text-xs text-muted-foreground">Enter the macros for one serving of this meal.</p>
      <div className="grid grid-cols-2 gap-2">{primaryKeys.map(renderField)}</div>
      <button
        type="button"
        className="text-xs text-muted-foreground hover:text-foreground"
        onClick={() => setShowAdvanced((v) => !v)}
      >
        {showAdvanced ? "Hide" : "Show"} more nutrients
      </button>
      {showAdvanced && <div className="grid grid-cols-2 gap-2">{advancedKeys.map(renderField)}</div>}
      {nutrients && <NutrientSummary n={nutrients} />}
      <Button
        className="w-full"
        disabled={pending || save.editsLocked || !name.trim() || !nutrients}
        onClick={() => name.trim() && nutrients && submitSave({
          name: name.trim(), meal, items: items.trim() || null, nutrients,
        })}
      >
        {save.busy && <Spinner className="size-4 text-primary-foreground" />}
        Save meal
      </Button>
    </fieldset>
    <FormWriteError id={saveErrorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
    </div>
  ), [save]);
}

function NutrientSummary({ n }: { n: Nutrients }) {
  const macros: { label: string; v: number; cls: string }[] = [
    { label: "Cal", v: Math.round(n.calories), cls: "" },
    { label: "P", v: Math.round(n.protein_g), cls: "text-steel" },
    { label: "C", v: Math.round(n.carbs_g), cls: "text-ochre" },
    { label: "F", v: Math.round(n.fat_g), cls: "text-clay" },
  ];
  return (
    <div className="flex items-center justify-around rounded-md border bg-muted py-2 text-center">
      {macros.map((m) => (
        <div key={m.label}>
          <p className={cn("text-base font-bold tabular-nums", m.cls)}>{m.v}</p>
          <p className="text-[11px] uppercase tracking-wide text-muted-foreground">{m.label}</p>
        </div>
      ))}
      <Check className="size-4 text-muted-foreground" />
    </div>
  );
}

/**
 * Estimate a meal from a description or a photograph.
 *
 * Two tiers. The description box always works — it is a deterministic offline parser on the
 * server and needs no model, no configuration and no network egress. The camera appears only
 * when the deployment actually has a vision model (`status.photo`), so a default install
 * shows a working "describe it" box rather than a button that fails after an upload.
 *
 * Nothing is saved until the user reviews and confirms the proposed rows: that step is a
 * compliance control, not just UX — what persists is user-entered data the model pre-filled.
 */
function EstimateTab({
  familyId,
  memberId,
  loggedOn,
  meal,
  units,
  pending,
  busy: saving = pending,
  onConfirm,
  renderContent,
  active,
}: {
  familyId: string;
  memberId: string;
  loggedOn: string;
  meal: Meal;
  units: NutritionUnits;
  pending: boolean;
  busy?: boolean;
  onConfirm: (body: Record<string, unknown>) => void;
  renderContent: (content: ReactNode) => ReactNode;
  active: boolean;
}) {
  const [description, setDescription] = useState("");
  const [rows, setRows] = useState<EstimatedItem[] | null>(null);
  const [disclosure, setDisclosure] = useState("");
  const [photoId, setPhotoId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [consentHost, setConsentHost] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  // Page-level, cached: `photo` is false on any install without a vision model, and the
  // camera must never flicker in while this resolves.
  const status = useQuery({
    queryKey: ["food-estimate-status", familyId],
    queryFn: () => api.foodEstimateStatus(familyId),
    staleTime: 10 * 60_000,
    enabled: active,
    retry: false,
  });
  const flag = useOperatorFlag();
  // Twin: Android FoodEstimate.kt / iOS FoodEstimateDialog.swift.
  const canPhoto = flag("food_estimate_photo") && status.data?.photo === true;

  const run = useMutation({
    mutationFn: async (input: { description?: string; meal_photo_id?: string }) =>
      api.estimateFood(familyId, { member_id: memberId, ...input }),
    onSuccess: (out) => {
      const items = out.items ?? [];
      setRows(items);
      setDisclosure(out.ai_disclosure ?? "");
      setError(items.length ? null : "We couldn't find any food in that.");
    },
    onError: (err) => {
      // The photo's uploader hasn't agreed — the caller's own consent can't fix that, so no
      // prompt; describing the meal still works.
      if (err instanceof ApiError && err.status === 409 && (err.detail === "ai_photo_uploader_consent_required" || err.message === "ai_photo_uploader_consent_required")) {
        setError(AI_PHOTO_UPLOADER_CONSENT_REQUIRED);
        return;
      }
      if (err instanceof ApiError && err.status === 409) {
        setConsentHost(status.data?.provider_host ?? "the configured AI provider");
        return;
      }
      setError(estimateErrorMessage(err));
    },
  });

  // The photo upload is its own frozen attempt and key — the resized JPEG bytes,
  // person, day and meal — separate from the later batch confirmation's key. A lost answer keeps
  // "Use a photo" locked with Retry of the same bytes and key (the server replays the stored
  // photo, never a second blob); a definite refusal lets the next photo start a new attempt.
  const photoErrorId = useId();
  const [nextPhoto, setNextPhoto] = useState<Blob | null>(null);
  const upload = useFormWrite<Parameters<typeof api.uploadMealPhoto>[1], Awaited<ReturnType<typeof api.uploadMealPhoto>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "meal-photos" },
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.uploadMealPhoto(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }),
    }),
    failureMessage: (err) => (err instanceof ApiError && err.status < 500 ? estimateErrorMessage(err) : null),
    // A definite refusal (policy, rate limit, unreadable image) stored nothing: the tab stays
    // editable and the next photo corrects this attempt under the same key. TWIN: Android
    // EstimateTab upload / iOS FoodEstimatePanel uploadPhoto.
    correctable: isDefiniteRefusal,
    onAcknowledged: (ack) => {
      if (ack.outcome !== "confirmed") return;
      setPhotoId(ack.result.id);
      run.mutate({ meal_photo_id: ack.result.id });
    },
  });
  useEffect(() => {
    if (!nextPhoto) return;
    const body = { member_id: memberId, logged_on: loggedOn, meal, file: nextPhoto };
    if (upload.snapshot && upload.phase === "failed") {
      // A spent key cannot be corrected: retire it, then send the new photo next render.
      if (upload.editsLocked) { upload.clear(); return; }
      setNextPhoto(null);
      upload.correct(body);
      void upload.submit(body);
      return;
    }
    if (upload.snapshot) return;
    setNextPhoto(null);
    void upload.submit(body);
  }, [nextPhoto, upload, memberId, loggedOn, meal]);
  const photoLocked = upload.editsLocked && upload.phase !== "failed";

  const consent = useMutation({
    mutationFn: () => api.grantFoodPhotoConsent(familyId),
    onSuccess: () => {
      setConsentHost(null);
      status.refetch();
      if (photoId) run.mutate({ meal_photo_id: photoId });
    },
    onError: () => setError("We couldn't record your choice. Please try again."),
  });

  const discard = () => {
    // The photo was stored before the estimate ran; abandoning the card should not leave it.
    if (photoId) void api.deleteMealPhoto(familyId, photoId).catch(() => undefined);
    setPhotoId(null);
    setRows(null);
    setDisclosure("");
    setError(null);
  };

  const busy = run.isPending || upload.busy;

  if (rows) {
    return renderContent((
      <EstimateReview
        rows={rows}
        units={units}
        disclosure={disclosure}
        pending={pending}
        busy={saving}
        onChange={setRows}
        onBack={discard}
        onConfirm={() =>
          onConfirm({
            member_id: memberId,
            logged_on: loggedOn,
            meal,
            meal_photo_id: photoId,
            entries: rows
              .filter((r) => r.nutrients)
              .map((r) => ({
                name: r.name,
                quantity: r.quantity,
                serving_unit: r.serving_unit,
                nutrients: r.nutrients,
                source: r.source,
                confidence: r.confidence,
              })),
          })
        }
      />
    ));
  }

  return renderContent((
    <fieldset disabled={pending} className="space-y-3 py-2">
      <Field label="Describe what you ate" htmlFor="af-estimate">
        <Textarea
          id="af-estimate"
          rows={3}
          value={description}
          onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) =>
            setDescription(e.target.value)
          }
          placeholder="two eggs, wholemeal toast and a black coffee"
        />
      </Field>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          disabled={busy || !description.trim()}
          onClick={() => {
            setError(null);
            run.mutate({ description: description.trim() });
          }}
        >
          {busy ? <Spinner className="size-4" /> : null} Estimate
        </Button>
        {canPhoto && (
          <>
            <input
              ref={fileRef}
              type="file"
              accept="image/*"
              capture="environment"
              className="sr-only"
              aria-label="Photograph your meal"
              aria-describedby={photoErrorId}
              disabled={photoLocked}
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (!file || photoLocked) return;
                setError(null);
                // Freeze the resized bytes once; a Retry never re-encodes the picker's file.
                void toJpeg1024(file).then(
                  (jpeg) => setNextPhoto(jpeg),
                  (err) => setError(estimateErrorMessage(err)),
                );
              }}
            />
            <Button
              variant="outline"
              disabled={busy || photoLocked}
              aria-label="Photograph your meal"
              onClick={() => fileRef.current?.click()}
            >
              <Camera className="size-4" /> Use a photo
            </Button>
          </>
        )}
      </div>
      {upload.snapshot && (
        <FormWriteError id={photoErrorId} nothingToCorrect write={upload} onRetry={upload.retry} onStartNewAfterReview={upload.startNewAfterReview} />
      )}
      {error && <p role="alert" className="text-[12px] text-destructive">{error}</p>}
      <p className="text-[11px] text-muted-foreground">
        Estimates are rough — you'll be able to check and correct every line before it's saved.
      </p>

      <Dialog open={Boolean(consentHost)} onOpenChange={(o) => !o && setConsentHost(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Send this photo to {consentHost}?</DialogTitle>
            <DialogDescription>
              Your meal photo would leave this server and be sent to {consentHost} to be
              identified. Nothing else goes with it — no name, no age, no other health data.
              You can withdraw this at any time in Settings.
            </DialogDescription>
          </DialogHeader>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setConsentHost(null)}>
              Not now
            </Button>
            <Button disabled={consent.isPending} onClick={() => consent.mutate()}>
              Send it
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </fieldset>
  ));
}

/** The proposed rows, editable, with the unresolved ones asking to be named. */
function EstimateReview({
  rows,
  units,
  disclosure,
  pending,
  busy,
  onChange,
  onBack,
  onConfirm,
}: {
  rows: EstimatedItem[];
  units: NutritionUnits;
  disclosure: string;
  pending: boolean;
  busy: boolean;
  onChange: (rows: EstimatedItem[]) => void;
  onBack: () => void;
  onConfirm: () => void;
}) {
  const usable = rows.filter((r) => r.nutrients).length;
  return (
    <fieldset disabled={pending} className="space-y-3 py-2">
      {disclosure && (
        // EU AI Act Art. 50: the person must know a model produced these numbers. The
        // "Approx" chip is a data-quality label; this is the disclosure.
        <p className="rounded-md bg-muted/60 px-3 py-2 text-[11.5px] text-muted-foreground">
          {disclosure}
        </p>
      )}
      <ul className="space-y-2">
        {rows.map((row, i) => (
          <li key={`${row.raw_text}-${i}`} className="rounded-md border p-2">
            {row.nutrients ? (
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <p className="truncate text-[13px] font-medium">{row.name}</p>
                  <p className="truncate text-[11.5px] text-muted-foreground">
                    {formatServing(row.quantity, row.serving_unit, units)} ·{" "}
                    {Math.round(row.nutrients?.calories ?? 0)} kcal
                  </p>
                </div>
                <Button
                  variant="ghost"
                  size="icon"
                  className="size-7"
                  aria-label={`Remove ${row.name}`}
                  onClick={() => onChange(rows.filter((_, j) => j !== i))}
                >
                  <Trash2 className="size-4" />
                </Button>
              </div>
            ) : (
              <div className="space-y-1">
                <p className="text-[12px]">
                  We heard <span className="font-medium">{row.raw_text}</span> but couldn't
                  match it to a food.
                </p>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => onChange(rows.filter((_, j) => j !== i))}
                >
                  Skip it
                </Button>
              </div>
            )}
          </li>
        ))}
      </ul>
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onBack}>
          Start over
        </Button>
        <Button disabled={pending || usable === 0} onClick={onConfirm}>
          {busy ? <Spinner className="size-4" /> : null} Save {usable}{" "}
          {usable === 1 ? "item" : "items"}
        </Button>
      </div>
    </fieldset>
  );
}

/** Downscale to <=1024px on the longest edge and re-encode JPEG, BEFORE upload.
 *  This is also what makes an iPhone HEIC work: the server accepts only png/jpeg/webp and
 *  deliberately adds no HEIF decoder (it would widen the image-parser attack surface). */
async function toJpeg1024(file: File): Promise<Blob> {
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, 1024 / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("canvas unavailable");
  ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close?.();
  const blob = await new Promise<Blob | null>((resolve) =>
    canvas.toBlob(resolve, "image/jpeg", 0.85),
  );
  if (!blob) throw new Error("could not read that image");
  return blob;
}

/** 409 `ai_photo_uploader_consent_required`. Twins: Android FoodEstimate.kt / iOS FoodEstimateDialog.swift. */
export const AI_PHOTO_UPLOADER_CONSENT_REQUIRED = "The person who added this photo hasn't agreed to send photos to the AI service. They can turn it on in their own settings, or describe the meal instead.";

/** One place that turns the documented failure codes into something a person can act on. */
function estimateErrorMessage(err: unknown): string {
  if (!(err instanceof ApiError)) return "Couldn't estimate that meal. Try again in a moment.";
  // api.ts already turned a malware / scan rejection into its own sentence; the status mapping
  // below (422 "couldn't read that photo", 503 "estimating isn't available") would bury it.
  if (
    err.message === MALWARE_DETECTED_MESSAGE ||
    err.message === MALWARE_SCANNER_UNAVAILABLE_MESSAGE ||
    err.message === SCAN_PENDING_ERROR ||
    err.message === SCAN_BLOCKED_ERROR
  ) {
    return err.message;
  }
  switch (err.status) {
    case 404:
      return POLICY_DENIED_MESSAGE;
    case 503:
      return "Photo estimation isn't available here. Describe your meal instead.";
    case 413:
      return "That photo is too large.";
    case 415:
      return "That file isn't an image we can read.";
    case 422:
      return "We couldn't read that photo. Describe your meal instead.";
    case 429:
      return "Too many tries just now — give it a moment.";
    default:
      return err.message || "Couldn't estimate that meal. Try again in a moment.";
  }
}
