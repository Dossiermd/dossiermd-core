import { FeatureAvailabilityNotice, useFeatureReadGate } from "@/lib/featureFlags";
import { useUnitRole } from "@/lib/roles";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { sessionEpoch } from "@/lib/api";
import { useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FlaskConical, Plus, X } from "lucide-react";
import { type ReactNode, useEffect, useLayoutEffect, useId, useState } from "react";
import { toast } from "sonner";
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
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field, Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { DecimalInput } from "@/components/DecimalInput";
import { api, ApiError } from "@/lib/api";
import {
  FLAG_LABEL,
  humanizeAnalyte,
  isCritical,
  COLLECTION_DATE_NEEDED,
  LAB_DIALOG_INTRO,
  type RefSource,
  REPORT_FLAG_LABEL,
  REPORT_FLAG_NOT_MARKED,
  RANGE_UNREAD_NOTE,
  REPORT_FLAG_OPTIONS,
  rowFlag,
  seedRange,
  seedRefSource,
  suggestedRangeIn,
} from "@/lib/labs";
import type {
  AnalyteCatalogEntry,
  ExtractedLabResult,
  LabCatalog,
  LabPanel,
  Member,
  ResultFlag,
} from "@/lib/types";
import { DECIMAL_HINT, formatDecimalInput, parseNumber, today } from "@/lib/utils";

interface Row {
  key: string;
  label: string;
  /** A "text" row is a qualitative result — Positive/Negative/REACTIVE — which has no number
   *  and is compared to an expected TEXT rather than a numeric range. */
  kind: "number" | "text";
  /** The numeric value as typed, or (for a text row) the text result itself. */
  value: string;
  unit: string;
  refLow: string;
  refHigh: string;
  refText: string;
  notes: string;
  custom: boolean;
  /** For a CUSTOM row loaded from an existing panel: the analyte key it came in with. The row
   *  displays a humanised version of that key, and humanise->slug is not the identity for every
   *  key the API accepts (`a__b` shows as "A  b" and would re-slug to `a_b`), so re-deriving the
   *  key on save could rename the analyte — forking its trend — without the user touching it. */
  originalAnalyte: string;
  /** Where the row's range came from: a template pre-fill is
   *  `suggested`, a printed range `report`, any edit to a range field `user`; a saved row starts
   *  from its stored value. Sent as null whenever the row has no range.
   *  TWIN: Android/iOS AddLabPanelDialog row `refSource`. */
  refSource: RefSource | null;
  /** The flag printed on the report, recorded by the person; null = "Not marked".
   *  Sent as `flag`. TWIN: Android/iOS AddLabPanelDialog row `reportFlag`. */
  reportFlag: ResultFlag | null;
  /** A review row only: the report prints a range or flag the parser couldn't read. Any edit to
   *  either clears it. TWIN: Android/iOS row `rangeUnread`. */
  rangeUnread: boolean;
}

const emptyRow = (kind: Row["kind"] = "number"): Row => ({
  key: "",
  label: "",
  kind,
  value: "",
  unit: "",
  refLow: "",
  refHigh: "",
  refText: "",
  notes: "",
  custom: true,
  originalAnalyte: "",
  refSource: null,
  reportFlag: null,
  rangeUnread: false,
});

/** A stored report flag outside the dialog's choices (`normal`/`indeterminate`, only a raw API
 *  caller can set them) opens as "Not marked". */
const reportFlagChoice = (flag: ResultFlag | null | undefined): ResultFlag | null =>
  flag != null && REPORT_FLAG_OPTIONS.includes(flag) ? flag : null;

/** Prefill from a lab-report OCR extraction (see ParseDocumentPage) — the dialog opens
 *  seeded with these analytes + the source document link, for review-then-save. */
export interface LabPanelSeed {
  panelType: string;
  panelName?: string;
  collectedOn?: string | null;
  documentId?: string;
  results: ExtractedLabResult[];
}

const slug = (s: string) => s.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");

export function AddLabPanelDialog({
  familyId,
  member,
  catalog,
  panel,
  seed,
  trigger,
  primary,
  open: controlledOpen,
  onOpenChange: setControlledOpen,
  onSaved,
}: {
  familyId: string;
  member: Member;
  catalog: LabCatalog;
  /** When set, the dialog EDITS this panel instead of creating one (PATCH, same fields). */
  panel?: LabPanel | null;
  /** When set, the dialog prefills from an OCR extraction and links the source document. */
  seed?: LabPanelSeed | null;
  /** Custom trigger (defaults to the "Add results" button). Omit when using controlled `open`. */
  trigger?: ReactNode;
  /** The page's main action: the default trigger is filled instead of outlined. */
  primary?: boolean;
  open?: boolean;
  onOpenChange?: (o: boolean) => void;
  onSaved?: (panel: LabPanel) => void;
}) {
  const qc = useQueryClient();
  const decimalHintId = useId();
  const analyteMap: Record<string, AnalyteCatalogEntry> = Object.fromEntries(
    catalog.analytes.map((a) => [a.key, a]),
  );

  const [internalOpen, setInternalOpen] = useState(false);
  const open = controlledOpen ?? internalOpen;
  const setOpen = setControlledOpen ?? setInternalOpen;
  const { canEdit } = useUnitRole();
  // Declared before the gate, whose own cleanup aborts its signal: an unmount is not a denial, so it
  // leaves an unconfirmed attempt to be kept (`retainAcrossUnmount`).
  const unmounting = useRef(false);
  useLayoutEffect(() => {
    unmounting.current = false;
    return () => { unmounting.current = true; };
  }, []);
  const gate = useFeatureReadGate(["labs"], `${familyId}|${member.id}|${panel?.id ?? ""}|${seed?.documentId ?? ""}|${canEdit}`);
  const assertWrite = () => {
    gate.assertAvailable();
    if (!open || !canEdit || familyId !== gate.scopeKey[3]) throw new DOMException("Write unavailable", "AbortError");
  };
  const currentWrite = () => { try { gate.assertCurrent(); return true; } catch { return false; } };
  const [panelType, setPanelType] = useState("lipid");
  const [panelName, setPanelName] = useState("Lipid panel");
  const [collectedOn, setCollectedOn] = useState(today());
  const [fasting, setFasting] = useState(false);
  const [labName, setLabName] = useState("");
  const [notes, setNotes] = useState("");
  const [keepPrivate, setKeepPrivate] = useState(false);
  // A new panel's "Keep private" shows the unit's "Private by default"; a shown
  // "on" is sent, and an "off" nobody chose is left out so the server applies the setting (also
  // when this read hasn't answered). TWIN: Android PersistedLabPanelDialog / iOS AddLabPanelDialog.
  const [privacyTouched, setPrivacyTouched] = useState(false);
  const usage = useQuery({
    queryKey: ["usage", familyId],
    queryFn: () => api.unitUsage(familyId),
    enabled: open && !panel && !!familyId,
  });
  const defaultPrivate = usage.data?.default_private;
  useEffect(() => {
    if (open && !panel && !privacyTouched && defaultPrivate != null) setKeepPrivate(defaultPrivate);
  }, [open, panel, privacyTouched, defaultPrivate]);

  const rowsFor = (panelKey: string): Row[] => {
    const tmpl = catalog.panels.find((p) => p.key === panelKey);
    const keys = tmpl?.analytes ?? [];
    if (keys.length === 0) return [emptyRow()];
    return keys.map((k) => {
      const a = analyteMap[k];
      return {
        ...emptyRow(),
        key: k,
        label: a?.label ?? k,
        unit: a?.unit ?? "",
        refLow: a?.ref_low != null ? formatDecimalInput(a.ref_low) : "",
        refHigh: a?.ref_high != null ? formatDecimalInput(a.ref_high) : "",
        custom: false,
        refSource: seedRefSource(null, null, a?.ref_low ?? null, a?.ref_high ?? null),
      };
    });
  };
  const [rows, setRows] = useState<Row[]>(rowsFor("lipid"));

  const onPanelChange = (key: string) => {
    setPanelType(key);
    setPanelName(catalog.panels.find((p) => p.key === key)?.label ?? "");
    setRows(rowsFor(key));
  };
  const updateRow = (i: number, patch: Partial<Row>) =>
    setRows((rs) => rs.map((r, idx) => (idx === i ? { ...r, ...patch } : r)));
  // A suggestion holds only in a unit it can be stated in: while a row's range is still ours, a
  // unit edit re-derives it from the catalogue (`suggestedRangeIn`), or blanks its bounds. The row
  // stays `suggested` with blank bounds (sent as no range), so retyping the unit brings it back.
  // A printed or typed range is the person's and stays as entered. TWIN: Android/iOS `LabRow.withUnit`.
  const withUnit = (r: Row, unit: string): Partial<Row> => {
    if (r.refSource !== "suggested" || r.kind === "text") return { unit };
    const known = r.key ? analyteMap[r.key] : undefined;
    const range = known ? suggestedRangeIn(r.key, known.ref_low, known.ref_high, known.unit, unit) : null;
    return {
      unit,
      refLow: range?.low != null ? formatDecimalInput(range.low) : "",
      refHigh: range?.high != null ? formatDecimalInput(range.high) : "",
    };
  };
  const addRow = (kind: Row["kind"] = "number") => setRows((rs) => [...rs, emptyRow(kind)]);
  const removeRow = (i: number) => setRows((rs) => rs.filter((_, idx) => idx !== i));


  // TWIN: iOS AddLabPanelDialog.resetCreateFields / Android PersistedLabPanelDialog clears form memory on ACK.
  const reset = () => {
    onPanelChange("lipid");
    setCollectedOn(today());
    setFasting(false);
    setLabName("");
    setNotes("");
    setKeepPrivate(defaultPrivate ?? false);
    setPrivacyTouched(false);
  };

  // Fill every field from a stored panel, or from the body of an unconfirmed attempt.
  const hydrate = (from: Pick<LabPanel, "panel_type" | "panel_name" | "collected_on" | "fasting"> & {
    lab_name?: string | null;
    notes?: string | null;
    exclude_from_processing?: boolean | null;
    results: readonly (Pick<LabPanel["results"][number], "analyte"> & Partial<LabPanel["results"][number]>)[];
  }) => {
    setPanelType(from.panel_type);
    setPanelName(from.panel_name);
    setCollectedOn(from.collected_on);
    setFasting(from.fasting);
    setLabName(from.lab_name ?? "");
    setNotes(from.notes ?? "");
    setKeepPrivate(from.exclude_from_processing ?? false);
    setRows(
      from.results.map((r) => {
        const known = analyteMap[r.analyte];
        // A result with no number but a text value is qualitative. Capture value_text/ref_text/
        // notes too: the save path replaces the panel's results WHOLESALE, so anything not read
        // in here is deleted on the next save.
        const isText = r.value == null && r.value_text != null;
        return {
          key: known ? r.analyte : "",
          label: known ? known.label : humanizeAnalyte(r.analyte),
          kind: isText ? ("text" as const) : ("number" as const),
          value: isText ? (r.value_text ?? "") : r.value != null ? formatDecimalInput(r.value) : "",
          unit: r.unit ?? "",
          refLow: r.ref_low != null ? formatDecimalInput(r.ref_low) : "",
          refHigh: r.ref_high != null ? formatDecimalInput(r.ref_high) : "",
          refText: r.ref_text ?? "",
          notes: r.notes ?? "",
          custom: !known,
          originalAnalyte: r.analyte,
          refSource: r.ref_source ?? null,
          reportFlag: reportFlagChoice(r.report_flag),
          rangeUnread: false,
        };
      }),
    );
  };
  // Edit mode: hydrate every field from the panel being edited.
  useEffect(() => {
    if (panel) hydrate(panel);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [panel]);

  // Prefill from an OCR extraction: seed the panel type, collection date, and analyte rows
  // (mapping each extracted result to a Row; unknown analytes become custom rows).
  // Keyed on `open` as well as `seed`: closing the dialog resets the form, so without this a
  // user who dismissed it by accident lost the whole extraction and had to re-run the parse.
  useEffect(() => {
    if (!seed || !open || !gate.allowed || write.snapshot) return;
    setPanelType(seed.panelType);
    setPanelName(catalog.panels.find((p) => p.key === seed.panelType)?.label ?? "Imported results");
    // A report whose date nobody knows is asked for, never dated today.
    setCollectedOn(seed.collectedOn ?? "");
    setRows(
      seed.results.length === 0 ? [emptyRow()] : seed.results.map((r) => {
        const known = analyteMap[r.analyte];
        const unit = r.unit ?? known?.unit ?? "";
        // A report range we couldn't read stays blank: ours could call the value normal against it.
        const suggested = known && !r.range_unread
          ? suggestedRangeIn(r.analyte, known.ref_low, known.ref_high, known.unit, unit)
          : null;
        // Printed bounds win whole; the catalogue fills only a row with nothing printed.
        const range = seedRange(r.ref_low ?? null, r.ref_high ?? null,
          suggested?.low ?? null, suggested?.high ?? null);
        const base = {
          ...emptyRow(),
          key: known ? r.analyte : "",
          label: known ? known.label : r.analyte_label || r.analyte,
          custom: !known,
          reportFlag: reportFlagChoice(r.report_flag),
          rangeUnread: r.range_unread,
        };
        // A result printed only as a limit ("< 0.5") stays text, with its printed range and no
        // suggested one. TWIN: Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift seedRows.
        if (r.value_text) {
          return {
            ...base,
            kind: "text" as const,
            value: [r.value_text, r.unit].filter(Boolean).join(" "),
            refText: r.ref_text ?? "",
            refSource: r.ref_text ? ("report" as const) : null,
          };
        }
        return {
          ...base,
          value: r.value != null ? formatDecimalInput(r.value) : "",
          unit,
          refLow: range.low != null ? formatDecimalInput(range.low) : "",
          refHigh: range.high != null ? formatDecimalInput(range.high) : "",
          refSource: range.source,
        };
      }),
    );
    // analyteMap/catalog are stable per render; re-seed when the seed changes or on reopen.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seed, open, gate.allowed]);

  const parsedRows = rows.map((row) => ({
    row, value: parseNumber(row.value), refLow: parseNumber(row.refLow), refHigh: parseNumber(row.refHigh),
  }));
  const invalidNumbers = parsedRows.some(({ row, value, refLow, refHigh }) => row.kind === "number" && (
    (row.value.trim() !== "" && value === null) ||
    (row.refLow.trim() !== "" && refLow === null) ||
    (row.refHigh.trim() !== "" && refHigh === null)
  ));
  const numberError = (raw: string, parsed: number | null) =>
    raw.trim() && parsed === null ? "Enter a number using a dot or comma." : undefined;
  // A custom name without a slug is omitted, like a blank name; never merge unrelated rows as "custom".
  // TWIN: Android/iOS AddLabPanelDialog.valid requires a date and at least one sendable result.
  const sendableRows = parsedRows.filter(({ row: r }) =>
    r.value.trim() !== "" && (r.custom ? slug(r.label) !== "" : true));
  const valid = collectedOn !== "" && !invalidNumbers && sendableRows.length > 0;

  const { user } = useAuth();
  const epoch = sessionEpoch(), errorId = useId();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const buildBody = () => {
      const results = sendableRows
        .map(({ row: r, value, refLow, refHigh }) => {
          // A custom row keeps the key it arrived with unless the NAME was actually edited,
          // so re-saving an untouched panel can never rename its analyte.
          const renamed = r.label !== humanizeAnalyte(r.originalAnalyte);
          const analyte = r.custom
            ? r.originalAnalyte && !renamed
              ? r.originalAnalyte
              : slug(r.label)
            : r.key;
          const notes = r.notes.trim() || undefined;
          // An edit REPLACES the panel's results, so always send what the row holds: its
          // recorded report flag, and its range's source (null when it has no range).
          const flag = r.reportFlag ?? undefined;
          const hasRange = r.kind === "text" ? r.refText.trim() !== "" : refLow != null || refHigh != null;
          const ref_source = hasRange ? r.refSource : null;
          return r.kind === "text"
            ? {
                analyte,
                value_text: r.value.trim(),
                ref_text: r.refText.trim() || undefined,
                ref_source,
                flag,
                notes,
              }
            : {
                analyte,
                value: value!,
                unit: r.unit || undefined,
                ref_low: refLow ?? undefined,
                ref_high: refHigh ?? undefined,
                ref_source,
                flag,
                notes,
              };
        });
      const body = {
        panel_type: panelType,
        panel_name: panelName || "Test panel",
        collected_on: collectedOn,
        fasting,
        lab_name: labName.trim() || undefined,
        notes: notes.trim() || undefined,
        exclude_from_processing: panel || privacyTouched || keepPrivate ? keepPrivate : null,
        results,
      };
      return { member_id: member.id, document_id: seed?.documentId, ...body };
  };
  const saved = (saved: LabPanel) => {
      if (!currentWrite()) return;
      // Prefix key: refreshes the person-page card and the Labs page's all-family list.
      qc.invalidateQueries({ queryKey: ["lab-panels", familyId] });
      // ...and the per-analyte trend chart + reference band (a sibling key, so not covered above).
      qc.invalidateQueries({ queryKey: ["lab-trend", familyId] });
      if (seed?.documentId) {
        qc.invalidateQueries({ queryKey: ["documents", familyId] });
        qc.invalidateQueries({ queryKey: ["document", familyId, seed.documentId] });
      }
      toast.success(panel ? "Panel updated" : "Results saved");
      onSaved?.(saved);
      setOpen(false);
      reset();
  };
  const mutation = useMutation({
    mutationFn: gate.guard(async () => {
      assertWrite();
      return api.updateLabPanel(familyId, panel!.id, { ...buildBody(), lab_name: labName.trim() || null, notes: notes.trim() || null });
    }),
    onSuccess: saved,
    onError: (err) => {
      if (!currentWrite() || (err instanceof DOMException && err.name === "AbortError")) return;
      toast.error(err instanceof ApiError ? err.message : "Could not save.");
    },
  });
  const write = useFormWrite<ReturnType<typeof buildBody>, LabPanel>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: member.id,
      endpoint: seed?.documentId ? `lab-panels/${seed.documentId}` : "lab-panels" },
    // A report's panel left unconfirmed comes back with its key when the report is reopened.
    retainAcrossUnmount: !!seed?.documentId,
    // replay an admitted snapshot under the read fence even after a recheck error.
    send: gate.guardRead(async (snapshot) => {
      if (!canEdit || familyId !== gate.scopeKey[3]) throw new DOMException("Write unavailable", "AbortError");
      return { outcome: "confirmed", result: await api.createLabPanel(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) };
    }),
    failureMessage: (err) => err instanceof ApiError && err.status === 422 ? err.message : null,
    onAcknowledged: (ack) => { if (ack.outcome === "confirmed") saved(ack.result); },
  });
  const currentForm = useRef(write);
  currentForm.current = write;
  useEffect(() => {
    if (!gate.allowed) return;
    const retire = () => { if (unmounting.current) return; currentForm.current.clear(); reset(); setConfirmLeave(false); };
    const signal = gate.signal;
    signal.addEventListener("abort", retire);
    return () => signal.removeEventListener("abort", retire);
    // Revalidation keeps this signal; resolved denial or a source/scope change retires it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [gate.signal, gate.allowed]);
  const scope = [familyId, user?.id, epoch, member.id].join(":");
  const previousScope = useRef(scope);
  useEffect(() => {
    if (previousScope.current === scope) return;
    previousScope.current = scope; reset(); setConfirmLeave(false);
    typedHere.current = false;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope]);
  // An attempt this form did not send itself was kept from an earlier visit: show what it holds.
  const typedHere = useRef(false);
  const attempt = write.snapshot;
  useEffect(() => {
    if (panel || typedHere.current || !attempt) return;
    hydrate({ ...attempt.body, results: attempt.body.results.map(({ flag, ...r }) => ({ ...r, report_flag: flag })) });
    // Left out of the attempt, the flag is the family's "Private by default".
    setKeepPrivate(attempt.body.exclude_from_processing ?? defaultPrivate ?? false);
    setPrivacyTouched(attempt.body.exclude_from_processing != null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attempt?.key, scope]);
  useEffect(() => {
    const clear = () => { reset(); setConfirmLeave(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);



  return (
    <>
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (!o && (mutation.isPending || write.busy)) return;
        if (!o && write.unconfirmed) { setConfirmLeave(true); return; }
        setOpen(o);
        if (!o) {
          // A refused panel stored nothing: its fields stay for the next open, under a new key.
          if (!write.snapshot) reset();
          else if (!write.editsLocked) write.clear();
        }
      }}
    >
      {controlledOpen === undefined && (
        <DialogTrigger asChild>
          {trigger ?? (
            <Button size="sm" className="h-auto flex-wrap whitespace-normal py-1" variant={primary ? "default" : "outline"}>
              <FlaskConical /> Add results
            </Button>
          )}
        </DialogTrigger>
      )}
      <DialogContent hideClose={mutation.isPending || write.busy} className="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
        <form aria-describedby={write.error ? errorId : undefined}
          onSubmit={(e) => {
            e.preventDefault();
            if (!valid) return;
            try { assertWrite(); } catch { return; }
            typedHere.current = true;
            if (panel) mutation.mutate();
            else { const body = buildBody(); write.correct(body); void write.submit(body); }
          }}
        >
          <FeatureAvailabilityNotice />
          <fieldset disabled={!panel && write.editsLocked} className="min-w-0">
          <DialogHeader>
            <DialogTitle>{panel ? "Edit test results" : "Record test results"}</DialogTitle>
            <DialogDescription>
              For {member.display_name}. {LAB_DIALOG_INTRO}
            </DialogDescription>
          </DialogHeader>
          <div className="mt-4 space-y-4">
            <div className="grid grid-cols-2 gap-3">
              <Field label="Panel" htmlFor="lp-type">
                <Select id="lp-type" value={panelType} onChange={(e) => onPanelChange(e.target.value)}>
                  {catalog.panels.map((p) => (
                    <option key={p.key} value={p.key}>
                      {p.label}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Collected on" htmlFor="lp-date">
                <Input
                  id="lp-date"
                  type="date"
                  required
                  value={collectedOn}
                  onChange={(e) => setCollectedOn(e.target.value)}
                />
                {!collectedOn && <p className="text-xs text-muted-foreground">{COLLECTION_DATE_NEEDED}</p>}
              </Field>
            </div>
            <Field label="Panel name" htmlFor="lp-name">
              <Input id="lp-name" value={panelName} onChange={(e) => setPanelName(e.target.value)} />
            </Field>

            <div className="rounded-md border">
              <div className="divide-y">
                {parsedRows.map(({ row: r, value, refLow, refHigh }, i) => {
                  // The report's own flag when recorded, else the row's own range (never a
                  // catalogue threshold) — the flag the server will store.
                  const flag =
                    r.kind === "text"
                      ? rowFlag(r.reportFlag, null, null, null, r.value, r.refText)
                      : rowFlag(r.reportFlag, value, refLow, refHigh);
                  const flagColor = isCritical(flag)
                    ? "text-destructive"
                    : flag === "high" || flag === "low" || flag === "abnormal"
                      ? "text-ochre"
                      : flag === "normal"
                        ? "text-success"
                        : "text-muted-foreground";
                  return (
                    <div
                      key={i}
                      className="grid grid-cols-2 items-start gap-3 px-3 py-2"
                    >
                      {r.custom ? (
                        <Input
                          className="col-span-2"
                          placeholder="Analyte name"
                          value={r.label}
                          onChange={(e) => updateRow(i, { label: e.target.value })}
                          aria-label="Analyte name"
                        />
                      ) : (
                        <span className="col-span-2 truncate text-sm">
                          {r.label}
                          {analyteMap[r.key]?.loinc ? (
                            <span className="ml-1.5 text-[10px] font-medium text-muted-foreground">
                              LOINC {analyteMap[r.key]?.loinc}
                            </span>
                          ) : null}
                        </span>
                      )}
                      {r.kind === "text" ? (
                        <>
                          <Input
                            placeholder="Result"
                            value={r.value}
                            onChange={(e) => updateRow(i, { value: e.target.value })}
                            aria-label={`${r.label || "Analyte"} result`}
                          />
                          <Input
                            placeholder="Expected"
                            value={r.refText}
                            onChange={(e) => updateRow(i, { refText: e.target.value, refSource: "user" })}
                            aria-label={`${r.label || "Analyte"} expected result`}
                          />
                        </>
                      ) : (
                      <>
                      <DecimalInput
                        label={`${r.label || "Analyte"} value`}
                        showHint={false} hintId={`${decimalHintId}-${i}`}
                        value={r.value}
                        onChange={(raw) => updateRow(i, { value: raw })}
                        error={numberError(r.value, value)}
                      />
                      <Field label={`${r.label || "Analyte"} unit`} htmlFor={`lab-unit-${i}`}>
                        <Input id={`lab-unit-${i}`} value={r.unit}
                          onChange={(e) => updateRow(i, withUnit(r, e.target.value))} />
                      </Field>
                      <div className="col-span-2 grid grid-cols-2 gap-3">
                        <DecimalInput
                          label={`${r.label || "Analyte"} reference low`}
                          showHint={false} hintId={`${decimalHintId}-${i}`}
                          placeholder="lo"
                          value={r.refLow}
                          onChange={(raw) => updateRow(i, { refLow: raw, refSource: "user", rangeUnread: false })}
                          error={numberError(r.refLow, refLow)}
                        />
                        <DecimalInput
                          label={`${r.label || "Analyte"} reference high`}
                          showHint={false} hintId={`${decimalHintId}-${i}`}
                          placeholder="hi"
                          value={r.refHigh}
                          onChange={(raw) => updateRow(i, { refHigh: raw, refSource: "user", rangeUnread: false })}
                          error={numberError(r.refHigh, refHigh)}
                        />
                      </div>
                      {/* One hint per numeric row; twins: Android/iOS LabsScreen. */}
                      <p id={`${decimalHintId}-${i}`} className="col-span-2 text-xs text-muted-foreground">{DECIMAL_HINT}</p>
                      </>
                      )}
                      {r.rangeUnread && (
                        <p className="col-span-2 text-xs text-foreground">{RANGE_UNREAD_NOTE}</p>
                      )}
                      {/* The report's own flag: "critical" comes only from
                          here. The visible label is the shared copy; the accessible name adds the
                          analyte so each row's control is distinguishable. */}
                      <div className="col-span-2 space-y-1.5">
                        <Label htmlFor={`lab-report-flag-${i}`}>{REPORT_FLAG_LABEL}</Label>
                        <Select
                          id={`lab-report-flag-${i}`}
                          aria-label={`${r.label || "Analyte"}: ${REPORT_FLAG_LABEL}`}
                          value={r.reportFlag ?? ""}
                          onChange={(e) => updateRow(i, { reportFlag: reportFlagChoice(e.target.value as ResultFlag), rangeUnread: false })}
                        >
                          <option value="">{REPORT_FLAG_NOT_MARKED}</option>
                          {REPORT_FLAG_OPTIONS.map((f) => (
                            <option key={f} value={f}>{FLAG_LABEL[f]}</option>
                          ))}
                        </Select>
                      </div>
                      <div className="col-span-2 flex items-center justify-end gap-1">
                        <span className={`text-xs font-medium ${flagColor}`}>{FLAG_LABEL[flag]}</span>
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          onClick={() => removeRow(i)}
                          aria-label="Remove analyte"
                          title={`Remove ${r.label || "analyte"}`}
                          className="-mr-2 text-muted-foreground hover:text-foreground"
                        >
                          <X className="size-4" aria-hidden="true" />
                        </Button>
                      </div>
                    </div>
                  );
                })}
              </div>
              <div className="flex w-full divide-x border-t">
                <button
                  type="button"
                  onClick={() => addRow("number")}
                  className="flex flex-1 items-center justify-center gap-1 px-3 py-2 text-sm text-muted-foreground hover:text-foreground"
                >
                  <Plus className="size-3.5" /> Add analyte
                </button>
                {/* Qualitative results (Positive/Negative/REACTIVE) have no number and no
                    numeric range. Without this they could only be created through the API —
                    and the panel editor would delete any that already existed. */}
                <button
                  type="button"
                  onClick={() => addRow("text")}
                  className="flex flex-1 items-center justify-center gap-1 px-3 py-2 text-sm text-muted-foreground hover:text-foreground"
                >
                  <Plus className="size-3.5" /> Add text result
                </button>
              </div>
            </div>

            <div className="flex items-center justify-between">
              <label className="flex items-center gap-2 text-sm font-medium" htmlFor="lp-fasting">
                Fasting sample
              </label>
              <Switch id="lp-fasting" checked={fasting} onCheckedChange={setFasting} />
            </div>
            <div className="flex items-start justify-between gap-3">
              <label className="text-sm font-medium" htmlFor="lp-private">
                Keep private
                <span className="mt-0.5 block text-xs font-normal text-muted-foreground">
                  Hidden from physician reports, share links, the assistant and the caregiver
                  overview. Still visible to you here.
                </span>
              </label>
              <Switch id="lp-private" checked={keepPrivate} onCheckedChange={(v) => { setKeepPrivate(v); setPrivacyTouched(true); }} />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Lab / provider" htmlFor="lp-lab" hint="Optional.">
                <Input id="lp-lab" value={labName} onChange={(e) => setLabName(e.target.value)} />
              </Field>
              <Field label="Notes" htmlFor="lp-notes" hint="Optional.">
                <Textarea id="lp-notes" value={notes} onChange={(e) => setNotes(e.target.value)} rows={1} />
              </Field>
            </div>

            <Button type="submit" className="w-full" disabled={!gate.canWrite || !canEdit || mutation.isPending || !valid}>
              {mutation.isPending && <Spinner className="size-4 text-primary-foreground" />}
              {panel ? "Save changes" : "Save results"}
            </Button>
          </div>
          </fieldset>
          {!panel && <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />}
        </form>
      </DialogContent>
    </Dialog>
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => setOpen(false)} />
    </>
  );
}
