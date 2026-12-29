import { GuardedDialog } from "@/components/LeaveFormDialog";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { toast } from "sonner";
import { DecimalInput } from "@/components/DecimalInput";
import { FormWriteError } from "@/components/FormWriteError";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Disclosure } from "@/components/ui/disclosure";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { sectionReadError } from "@/lib/readState";
import { supplyUnitNow } from "@/lib/regimenCreation";
import type { Schemas } from "@/lib/schema";
import {
  removeStockEventLabel,
  stockDialogDescription,
  stockEventLine,
  stockQuantityError,
  SUPPLY_COPY,
  supplyHistoryCaption,
  supplyLine,
} from "@/lib/supply";
import type { Supplement } from "@/lib/types";
import { useFormWrite } from "@/lib/useFormWrite";
import { cn, formatDecimalInput, formatShortDay, parseNumber } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";

/**
 * The stack card's supply block. The server
 * computes every quantity, status and date; this words them through lib/supply.ts and offers the
 * two stock writes. Android `SupplyPanel` (ui/SupplementsScreen.kt) and iOS mirror it:
 *  - the status line (`supplyLine`, toned by status: low ochre, out danger, the rest muted — the
 *    words carry the meaning) and the history caption, dates through the account's short day;
 *  - for writers, Refilled and Count… open one dialog (`POST …/stock`, keyed, answers the item).
 *    An unresolved attempt (a lost answer) is held for the session, in memory, per item — beyond
 *    this panel, so leaving the page and coming back reopens it frozen under its key and Retry
 *    replays rather than recording a second refill. A session boundary, or another user or
 *    family, drops it; so does a reload (memory only: the amount is medical data);
 *  - "Supply history" reads the ledger only once opened, for every role; ✕ only on a `removable`
 *    row and only for writers. DELETE has no key: a 404 (the entry already gone, e.g. our own
 *    lost answer) is done, and the item and history are read again either way.
 */

type StockKind = Schemas["StockEventIn"]["kind"];
type SupplyOut = Schemas["SupplyOut"];

/** The status line's tone class. */
export function supplyToneClass(status: string): string {
  if (status === "low") return "text-ochre";
  if (status === "out") return "text-destructive";
  return "text-muted-foreground";
}

/** Every supplement read (the stack, Home, the history) lives under this prefix. */
const regimenKey = (familyId: string) => ["supplements", familyId];

/** The server's own sentence for a supply refusal (`supply_not_tracked`: tracking was switched off
 * elsewhere; `supply_event_locked`), shown ahead of the form's recovery copy. Any other failure keeps
 * the form's own wording. TWIN: Android ui/SupplyPanel.kt / iOS UI/SupplyPanel.swift
 * `supplyRefusalMessage`. */
export function supplyRefusalMessage(failure: unknown): string | null {
  if (!(failure instanceof ApiError) || !failure.isApiResponse || failure.status !== 409) return null;
  const code = (failure.detail as { code?: unknown } | null | undefined)?.code;
  return code === "supply_not_tracked" || code === "supply_event_locked" ? failure.message : null;
}

export function SupplyPanel({
  familyId,
  memberId,
  supplement,
}: {
  familyId: string;
  memberId: string;
  supplement: Supplement;
}) {
  useFormatPreferences();
  const [dialog, setDialog] = useState<StockKind | null>(null);
  const supply = supplement.supply;
  if (!supply) return null;
  const now = Date.now();
  const day = (iso: string | null) => (iso ? formatShortDay(iso, now) : null);
  const caption = supplyHistoryCaption(day(supply.last_refill_at), day(supply.counted_at));
  return (
    <div className="space-y-1.5 border-t pt-3">
      <p className={cn("text-[12.5px] font-semibold [overflow-wrap:anywhere]", supplyToneClass(supply.status))}>
        {supplyLine(supply, day(supply.enough_until))}
      </p>
      {caption && <p className="text-[11.5px] text-muted-foreground">{caption}</p>}
      <WriteGate block>
        <div className="flex flex-wrap gap-2 pt-1">
          <Button type="button" size="sm" variant="outline" onClick={() => setDialog("refill")}>
            {SUPPLY_COPY.action_refill}
          </Button>
          <Button type="button" size="sm" variant="outline" onClick={() => setDialog("count")}>
            {SUPPLY_COPY.action_count}
          </Button>
        </div>
      </WriteGate>
      <SupplyHistory familyId={familyId} memberId={memberId} supplement={supplement} />
      <StockDialog
        familyId={familyId}
        memberId={memberId}
        supplement={supplement}
        supply={supply}
        kind={dialog}
        onClose={() => setDialog(null)}
      />
    </div>
  );
}

/** Refilled / Count…: one dialog, one keyed write. An unresolved attempt reopens as it was sent,
 * whichever button opens it — also after the panel was left and shown again, because the write
 * retains it across unmount (`retainAcrossUnmount`, owned per item by the item's stock endpoint).
 * TWIN: Android MainViewModel.supplyMemoryFor (`supply-stock-<item id>`) / iOS CreateSubmitStore
 * (`supplements/<item id>/stock`). */
function StockDialog({
  familyId,
  memberId,
  supplement,
  supply,
  kind,
  onClose,
}: {
  familyId: string;
  memberId: string;
  supplement: Supplement;
  supply: SupplyOut;
  /** Which button opened the dialog; null while it is closed. */
  kind: StockKind | null;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const fieldId = useId();
  const errorId = useId();
  const [raw, setRaw] = useState("");
  const [openedUnit, setOpenedUnit] = useState(supply.unit);
  const write = useFormWrite<{ payload: Schemas["StockEventIn"]; target: string }, Supplement>({
    // One owner per item: two items of one person must never share (or restore) an attempt.
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: `supplements/${supplement.id}/stock` },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.recordSupplyStock(owner.familyId, body.target, body.payload, { idempotencyKey: key }) }),
    failureMessage: supplyRefusalMessage,
    retainAcrossUnmount: true,
    onAcknowledged: () => {
      onClose();
      return qc.invalidateQueries({ queryKey: regimenKey(familyId) });
    },
  });
  const open = kind !== null;
  // Each opening starts afresh — a refill on the pack size, a count empty — unless an attempt is
  // still unresolved, which keeps its own kind and amount (read back from the attempt: this panel
  // may be new since it was sent).
  const [wasOpen, setWasOpen] = useState(open);
  if (wasOpen !== open) {
    setWasOpen(open);
    if (open) {
      setOpenedUnit(supply.unit);
      setRaw(write.snapshot && write.unconfirmed ? formatDecimalInput(write.snapshot.body.payload.quantity)
        : kind === "refill" && supply.pack_size !== null ? formatDecimalInput(supply.pack_size) : "");
    }
  }
  // A refusal stored nothing. One left with its page, and so never closed, must not come back.
  useEffect(() => {
    if (open && write.snapshot && !write.unconfirmed) write.clear();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  // The amount is typed in the unit shown, so a unit changed elsewhere never replaces it unasked: the
  // server refuses it and names the new one, which is shown from then on.
  const unit = supplyUnitNow(write.failure) ?? write.snapshot?.body.payload.expected_unit ?? openedUnit;
  const shown: StockKind = write.snapshot?.body.payload.kind ?? kind ?? "refill";
  const copy = shown === "refill"
    ? { title: SUPPLY_COPY.refill_title, field: SUPPLY_COPY.refill_field, button: SUPPLY_COPY.refill_button }
    : { title: SUPPLY_COPY.count_title, field: SUPPLY_COPY.count_field, button: SUPPLY_COPY.count_button };
  const problem = stockQuantityError(shown, raw);
  const submit = () => {
    const quantity = parseNumber(raw);
    if (problem || quantity === null || write.editsLocked) return;
    const body = { payload: { kind: shown, quantity, expected_unit: unit as Schemas["StockEventIn"]["expected_unit"] }, target: supplement.id };
    write.correct(body);
    void write.submit(body);
  };
  return (
    <GuardedDialog open={open} writes={[write]} onOpenChange={(o) => {
      if (o) return;
      // A refusal stored nothing: the next opening starts afresh.
      if (!write.unconfirmed) write.clear();
      onClose();
    }}>
      <DialogContent>
        <form onSubmit={(e) => { e.preventDefault(); submit(); }}>
          <DialogHeader>
            <DialogTitle>{copy.title}</DialogTitle>
            <DialogDescription>{stockDialogDescription(supplement.name, unit)}</DialogDescription>
          </DialogHeader>
          <fieldset disabled={write.editsLocked} aria-describedby={errorId} className="mt-4 space-y-4">
            <DecimalInput id={fieldId} label={copy.field} value={raw} onChange={setRaw}
              error={raw.trim() !== "" && problem ? problem : undefined} />
            <Button type="submit" className="w-full" disabled={!!problem || write.editsLocked}>
              {write.busy && <Spinner decorative className="size-4 text-primary-foreground" />}
              {copy.button}
            </Button>
          </fieldset>
          {write.error && <div className="mt-3">
            <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
          </div>}
        </form>
      </DialogContent>
    </GuardedDialog>
  );
}

/** The ledger, newest first, read when opened. */
function SupplyHistory({
  familyId,
  memberId,
  supplement,
}: {
  familyId: string;
  memberId: string;
  supplement: Supplement;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const history = useQuery({
    queryKey: [...regimenKey(familyId), memberId, "supply-stock", supplement.id],
    queryFn: () => api.listSupplyStock(familyId, supplement.id),
    enabled: open,
  });
  const refresh = () => qc.invalidateQueries({ queryKey: regimenKey(familyId) });
  const remove = useMutation({
    mutationFn: (eventId: string) => api.deleteSupplyStock(familyId, supplement.id, eventId),
    onSuccess: refresh,
    onError: (err) => {
      // No key on DELETE: a 404 means the entry is already gone (our own retry after a lost answer).
      if (!(err instanceof ApiError && err.status === 404)) {
        toast.error(err instanceof ApiError ? err.message : "Could not update.");
      }
      return refresh();
    },
  });
  const now = Date.now();
  const rows = history.data ?? [];
  return (
    <Disclosure label={SUPPLY_COPY.action_history} open={open} onOpenChange={setOpen}>
      {history.isPending ? (
        <div className="flex justify-center py-2"><Spinner /></div>
      ) : history.isError ? (
        <LoadError variant="inline" title={sectionReadError(SUPPLY_COPY.history_title.toLowerCase())}
          onRetry={() => void history.refetch()} retrying={history.isFetching} />
      ) : rows.length === 0 ? (
        <p className="text-[12.5px] text-muted-foreground">{SUPPLY_COPY.history_empty}</p>
      ) : (
        <>
          <ul aria-label={SUPPLY_COPY.history_title} className="divide-y">
            {rows.map((e) => {
              // Each row in the unit it was recorded in, never the item's.
              const date = formatShortDay(e.recorded_at, now);
              const label = e.kind === "refill" || e.kind === "count"
                ? removeStockEventLabel(e.kind, e.quantity, e.unit, date)
                : null;
              return (
                <li key={e.id} className="flex items-center gap-2 py-1.5 text-[12.5px]">
                  <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{stockEventLine(e.kind, e.quantity, e.unit)}</span>
                  <span className="shrink-0 text-muted-foreground">{date}</span>
                  {e.removable && label && (
                    <WriteGate>
                      <button
                        type="button"
                        aria-label={label}
                        title={label}
                        disabled={remove.isPending}
                        onClick={() => remove.mutate(e.id)}
                        className="-my-2 -mr-2 inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-full text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-40"
                      >
                        <X className="size-3.5" aria-hidden />
                      </button>
                    </WriteGate>
                  )}
                </li>
              );
            })}
          </ul>
          <p className="text-[11.5px] text-muted-foreground">{SUPPLY_COPY.history_note}</p>
        </>
      )}
    </Disclosure>
  );
}
