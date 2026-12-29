import { useMutation, useQueryClient } from "@tanstack/react-query";
import { SlidersHorizontal } from "lucide-react";
import { type ReactNode, useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { DecimalInput } from "@/components/DecimalInput";
import { FormError } from "@/components/ui/form-error";
import { isKnownMinor } from "@/lib/analytics";
import { api, ApiError } from "@/lib/api";
import { rangeBandError, rangeFieldError } from "@/lib/measurementBounds";
import { ownWrite } from "@/lib/realtime";
import { hasPersonalBounds, RangeCopy, shouldPrefillFromSuggestion, suggestedUpsert, suggestionBandText, suggestionNote, suggestionSource } from "@/lib/ranges";
import {
  drawableBand,
  effectiveRange,
  metricIsPaired,
  metricLabel,
  metricNormalRange,
  metricNormalRange2,
  type ResolvedBand,
} from "@/lib/schedule";
import { metricValueOrNull } from "@/lib/units";
import { DECIMAL_HINT, formatDecimalInput, parseNumber, today } from "@/lib/utils";
import type { Member, MetricRange, MetricType } from "@/lib/types";

/**
 * The one shared editor for a person's reference range on a metric. The range is the
 * person's own: they set a low/high band (and optional target), accept the product's
 * SUGGESTION (`suggested`, from the summary's `suggested_range`), or remove their range.
 * A blank field means no limit on that side. Used by the Measurements page and the
 * person-page MeasurementsCard (one concept, one component). Persists via the metric-ranges
 * endpoint; revalidates the cache. Copy: `RangeCopy` in lib/ranges.ts (twin of Android/iOS).
 */
export function EditRangeDialog({
  familyId,
  member,
  metric,
  customMetric,
  unit,
  override,
  suggested,
  trigger,
}: {
  familyId: string;
  member: Member;
  metric: MetricType;
  customMetric?: string | null;
  unit?: string | null;
  override?: MetricRange;
  /** The summary's `suggested_range` (canonical unit). `undefined` = none was delivered
   *  (offline / older server): the fields then fall back to the built-in band, which is an
   *  adult's, so a known child's stay empty. */
  suggested?: ResolvedBand | null;
  trigger?: ReactNode;
}) {
  const qc = useQueryClient();
  const hintId = useId();
  const [open, setOpen] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);
  // The suggestion in the shown unit; only AVAILABLE edges are drawable.
  const sug = suggested ? drawableBand(effectiveRange(suggested, metric, unit)) : null;
  // Only when NO suggestion was delivered do the fields fall back to the built-in (adult) band.
  const builtIn = suggested === undefined && !isKnownMinor(member, today());
  const def = builtIn ? metricNormalRange(metric, unit) : null;
  // A paired metric (blood pressure) needs a band per series, or the systolic one gets
  // shaded across the diastolic line too.
  const paired = metricIsPaired(metric);
  const def2 = builtIn ? metricNormalRange2(metric, unit) : null;
  const [low, setLow] = useState("");
  const [high, setHigh] = useState("");
  const [target, setTarget] = useState("");
  // The second band, for a paired metric's second value (BP diastolic).
  const [v2Low, setV2Low] = useState("");
  const [v2High, setV2High] = useState("");

  // Prefill the override converted into the unit currently shown (so editing a glucose
  // band saved in mmol/L while viewing mg/dL shows the right numbers), then save in that
  // unit — keeping the stored range consistent with the metric's current unit. PRE-FILL RULE
  // (`shouldPrefillFromSuggestion`): empty fields open on the suggestion (or, with none delivered,
  // the built-in band) only while the person has NO personal bound; once they have one, a blank
  // side stays blank — "Use suggested range" is the explicit way to fill it.
  const conv = (v: number | null | undefined): number | null =>
    v == null ? null : metricValueOrNull(metric, v, override?.unit, unit);
  const pre = (own: number | null, suggestion: number | undefined, fallback: number | undefined) => {
    const v = own ?? suggestion ?? fallback;
    return v != null ? formatDecimalInput(v) : "";
  };
  const sync = () => {
    const fillBlanks = shouldPrefillFromSuggestion(override);
    const s = fillBlanks ? sug : null;
    const d = fillBlanks ? def : null;
    const d2 = fillBlanks ? def2 : null;
    setLow(pre(conv(override?.low), s?.low, d?.low));
    setHigh(pre(conv(override?.high), s?.high, d?.high));
    setTarget(pre(conv(override?.target), undefined, undefined));
    setV2Low(pre(conv(override?.value2_low), s?.value2Low, d2?.low));
    setV2High(pre(conv(override?.value2_high), s?.value2High, d2?.high));
  };

  // "Use suggested range" fills only the sides the person has not set; null hides the action.
  const fill = suggestedUpsert(suggested, override, metric);

  const save = useMutation({
    mutationFn: async (action: "save" | "suggested" | "remove") => {
      const setRange = (body: Parameters<typeof api.setMetricRange>[1]) =>
        ownWrite(qc, familyId, "metric-ranges", () => api.setMetricRange(familyId, body));
      const base = {
        member_id: member.id,
        metric_type: metric,
        custom_metric: metric === "other" ? (customMetric ?? null) : null,
      };
      if (action === "remove") {
        if (!override) return;
        if (override.favorite) {
          // A favourite keeps its star: PUT the bounds null (the server leaves `favorite` alone).
          await setRange({
            ...base,
            unit: override.unit ?? unit ?? null,
            low: null,
            high: null,
            target: null,
            value2_low: null,
            value2_high: null,
          });
        } else {
          await ownWrite(qc, familyId, "metric-ranges", () => api.deleteMetricRange(familyId, override.id));
        }
        return;
      }
      if (action === "suggested") {
        // Canonical-unit suggestion values as received; every component already set is kept.
        if (fill) await setRange({ ...base, ...fill });
        return;
      }
      await setRange({
        ...base,
        unit: unit ?? null,
        low: parseNumber(low),
        high: parseNumber(high),
        target: parseNumber(target),
        value2_low: paired ? parseNumber(v2Low) : null,
        value2_high: paired ? parseNumber(v2High) : null,
      });
    },
    onSuccess: (_d, action) => {
      // The summary carries the resolved (personal) range and the suggestion: refetch it.
      qc.invalidateQueries({ queryKey: ["measurements", familyId] });
      toast.success(action === "remove" ? "Range removed" : "Reference range saved");
      setConfirmRemove(false);
      setOpen(false);
    },
  });
  const saveError = save.error &&
    (save.error instanceof ApiError ? save.error.message : "Could not save the range. Try again.");

  const label = metric === "other" ? (customMetric ?? "Custom metric") : metricLabel(metric);
  const u = unit ?? "";

  // The suggestion note: the delivered suggestion, else the built-in band the fields fell back to —
  // and only while the person has no bounds of their own (then the fields did not fall back to it).
  const noteText =
    suggestionBandText(sug) ??
    (def && shouldPrefillFromSuggestion(override) ? suggestionBandText({ low: def.low, high: def.high, value2Low: def2?.low, value2High: def2?.high }) : null);
  const noteSource = suggested ? suggestionSource(suggested.label) : RangeCopy.SOURCE_GENERAL;

  // Reject invalid optional drafts before PUT can turn them into cleared bounds. Inverted bands
  // still name both ends; decimal errors belong to the field containing the invalid text.
  // Twin: Android/iOS rangeBandError in Metrics.
  const bandError = rangeBandError(paired, low, high, v2Low, v2High, target);
  const lo = parseNumber(low), hi = parseNumber(high);
  const lo2 = parseNumber(v2Low), hi2 = parseNumber(v2High);
  const lowHighInverted = bandError !== DECIMAL_HINT && lo !== null && hi !== null && lo > hi;
  const v2Inverted = bandError !== DECIMAL_HINT && paired && lo2 !== null && hi2 !== null && lo2 > hi2;

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (save.isPending) return;
        setOpen(o);
        save.reset();
        if (o) sync();
      }}
    >
      <DialogTrigger asChild>
        {trigger ?? (
          <Button variant="outline" size="sm">
            <SlidersHorizontal /> Edit range
          </Button>
        )}
      </DialogTrigger>
      <DialogContent>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            // The dialog is portaled, but React still bubbles this submit to a form it is nested
            // in (the log dialog's capture line): saving a range must never save that reading.
            e.stopPropagation();
            // Keep invalid drafts in the form; only blank fields may serialize as null.
            if (bandError) return;
            save.mutate("save");
          }}
        >
          <DialogHeader>
            <DialogTitle>
              Reference range · {label} · {member.display_name}
            </DialogTitle>
            <DialogDescription>
              The range this person’s readings are compared with, and the shaded band on the chart.
              It is yours to set.
            </DialogDescription>
          </DialogHeader>
          <div className="mt-4 space-y-4">
            {noteText && (
              <p className="rounded-md border p-3 text-sm text-muted-foreground">
                {suggestionNote(noteText, u, noteSource)}
              </p>
            )}
            <div className="grid grid-cols-2 gap-3">
              <DecimalInput
                label={`${paired ? "Systolic low" : "Low"}${u ? ` (${u})` : ""}`}
                id="rng-low"
                showHint={false} hintId={hintId}
                aria-invalid={lowHighInverted || undefined}
                error={rangeFieldError(low) ?? undefined}
                value={low}
                onChange={setLow}
              />
              <DecimalInput
                label={`${paired ? "Systolic high" : "High"}${u ? ` (${u})` : ""}`}
                id="rng-high"
                showHint={false} hintId={hintId}
                aria-invalid={lowHighInverted || undefined}
                error={rangeFieldError(high) ?? undefined}
                value={high}
                onChange={setHigh}
              />
            </div>
            {paired && (
              <div className="grid grid-cols-2 gap-3">
                <DecimalInput
                  label={`Diastolic low${u ? ` (${u})` : ""}`}
                  id="rng-v2low"
                  showHint={false} hintId={hintId}
                  aria-invalid={v2Inverted || undefined}
                  error={rangeFieldError(v2Low) ?? undefined}
                  value={v2Low}
                  onChange={setV2Low}
                />
                <DecimalInput
                  label={`Diastolic high${u ? ` (${u})` : ""}`}
                  id="rng-v2high"
                  showHint={false} hintId={hintId}
                  aria-invalid={v2Inverted || undefined}
                  error={rangeFieldError(v2High) ?? undefined}
                  value={v2High}
                  onChange={setV2High}
                />
              </div>
            )}
            <p id={hintId} className="text-xs text-muted-foreground">{DECIMAL_HINT}</p>
            <DecimalInput
              label={`Target (optional)${u ? ` (${u})` : ""}`}
              id="rng-target"
              showHint={false} hintId={hintId}
              error={rangeFieldError(target) ?? undefined}
              value={target}
              onChange={setTarget}
              placeholder="e.g. a personal goal value"
            />
            <p className="text-xs text-muted-foreground">{RangeCopy.FIELD_BLANK_NOTE}</p>

            {bandError && bandError !== DECIMAL_HINT && (
              <p role="alert" className="text-[13px] text-destructive">
                {bandError}
              </p>
            )}
            {!confirmRemove && <FormError message={saveError} />}
            <Button type="submit" className="w-full" disabled={save.isPending || !!bandError}>
              {save.isPending && <Spinner className="size-4 text-primary-foreground" />}
              Save range
            </Button>
            {(fill || hasPersonalBounds(override)) && (
              <div className="flex flex-wrap justify-between gap-2">
                {fill && (
                  <Button type="button" variant="outline" size="sm" disabled={save.isPending} onClick={() => save.mutate("suggested")}>
                    {RangeCopy.USE_SUGGESTED}
                  </Button>
                )}
                {hasPersonalBounds(override) && (
                  <Button type="button" variant="ghost" size="sm" disabled={save.isPending} onClick={() => { save.reset(); setConfirmRemove(true); }}>
                    {RangeCopy.REMOVE_RANGE}
                  </Button>
                )}
              </div>
            )}
          </div>
        </form>
        {/* Removing can delete a range a clinician gave the person, with no undo: ask first. */}
        <ConfirmDialog
          open={confirmRemove}
          onOpenChange={(o) => {
            if (!o) { setConfirmRemove(false); save.reset(); }
          }}
          error={saveError}
          destructive
          title={RangeCopy.REMOVE_CONFIRM_TITLE}
          description={RangeCopy.REMOVE_CONFIRM_BODY}
          confirmLabel={RangeCopy.REMOVE_RANGE}
          cancelLabel={RangeCopy.KEEP_RANGE}
          loading={save.isPending}
          onConfirm={() => save.mutate("remove")}
        />
      </DialogContent>
    </Dialog>
  );
}
