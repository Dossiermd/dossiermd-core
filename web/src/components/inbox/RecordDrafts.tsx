import { useQuery } from "@tanstack/react-query";
import { Pencil, Plus, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { AddEventDialog } from "@/components/AddEventDialog";
import { AddSupplementDialog, supplementAsEdited, type SupplementUpdateBody } from "@/components/AddSupplementDialog";
import { InsuranceClaimDialog } from "@/components/insurance/InsuranceClaimDialog";
import { ListsWaitDialog, type ListQuery } from "@/components/insurance/InsuranceDialogParts";
import { MedicalExpenseDialog } from "@/components/insurance/MedicalExpenseDialog";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, ListRow } from "@/components/ui/section";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { useFeatureFlags } from "@/lib/featureFlags";
import {
  EMAIL_FILE_LABEL,
  LINKED_FILE_LABEL,
  NOTHING_TO_CHANGE,
  NO_FILE,
  PRIVATE_MEDICATIONS_NOTE,
  PRIVATE_RECORDS_NOTE,
  RECORDS_ADD,
  RECORDS_HEADING,
  RECORDS_HINT,
  RECORD_OTHER_PERSON,
  changedFields,
  draftChangesNothing,
  draftEditLabel,
  draftFits,
  draftRemoveLabel,
  effectiveLinkedFile,
  noFileLabel,
  pickerEmpty,
  pickerNoun,
  pickerTitle,
  recordDraftTitle,
  recordMenuItems,
  updateTargetFits,
  type Changes,
  type InboxItemDetail,
  type PickerKind,
  type RecordDraft,
  type RecordKind,
  type RecordMenuItem,
} from "@/lib/inbox";
import { claimStatusLabel, expenseCategoryLabel, formatMoney, type Claim, type Expense } from "@/lib/insurance";
import { readState, sectionReadError } from "@/lib/readState";
import type { Schemas } from "@/lib/schema";
import { doseLabel, supplementSummary } from "@/lib/supplements";
import type { Member, Supplement } from "@/lib/types";
import { effectiveTimeZone, formatClock, formatDate, isoDateInZone, today } from "@/lib/utils";

/** What an editor opens on before a card exists: a new record, or the record picked to update. */
type Fresh =
  | { kind: RecordKind; op: "create" }
  | { kind: "claim"; op: "update"; target: Claim }
  | { kind: "expense"; op: "update"; target: Expense }
  | { kind: "medication"; op: "update"; target: Supplement };

interface PickerRow {
  id: string;
  label: string;
  meta: string;
  open: Fresh;
}

let lastKey = 0;
const newKey = () => `record-${++lastKey}`;

const join = (parts: readonly (string | null | undefined | false)[]) => parts.filter(Boolean).join(" · ");
const money = (amount: number | null | undefined, currency: string | null | undefined) =>
  amount == null ? null : formatMoney(amount, currency);

// A record is named as its own page names it.
const claimLabel = (c: Claim) => c.provider || "Claim";
const expenseLabel = (e: Expense) => formatMoney(e.amount, e.currency);

// The summary line's fields, for a body or for the record it updates.
const claimPieces = (c: Pick<Schemas["InsuranceClaimUpdate"], "provider" | "status" | "billed_amount" | "currency">) => [
  c.provider || null,
  c.status ? claimStatusLabel(c.status) : null,
  money(c.billed_amount, c.currency),
];
const expensePieces = (e: Pick<Schemas["MedicalExpenseUpdate"], "paid_to" | "category" | "amount" | "currency">) => [
  e.paid_to || null,
  e.category ? expenseCategoryLabel(e.category) : null,
  money(e.amount, e.currency),
];
// A dose as the Medications row says it: the unit alone when there's no amount (as the phones'
// `doseLine`).
const medicationPieces = (s: { name?: string | null; dose?: number | null; dose_unit?: string | null }) => [
  s.name || null,
  doseLabel(s.dose ?? null, s.dose_unit ?? null) || null,
];
/** An update names its record, then only what it changes. */
const changeLine = (label: string, next: (string | null)[], before: (string | null)[]) =>
  join([label, ...next.filter((piece, i) => piece !== before[i])]);

/** An update's record with its saved change laid over it: what the card summarises and what the
 *  editor reopens on. The change uses the record's own field names, and differs only in
 *  optionality, hence the cast. */
const overlay = <T extends object>(target: T, changes?: object): T => ({ ...target, ...changes }) as T;

/** A medication change: the edit dialog's body against the medication as that dialog saves it
 *  untouched (`supplementAsEdited`), so how the dialog opens a pre-schedule row is no change the
 *  person made. A changed schedule also carries the body's `timing` whenever it differs from the
 *  STORED one. The dialog moves a pre-schedule time of day ("bedtime") onto dose 1 and sends no
 *  `timing` of its own, so without it a dose 1 set to "No label" leaves "bedtime" stored: every
 *  summary says "At bedtime" again, and the card reopens with it back on dose 1.
 *  TWIN: Android ui/Inbox.kt ↔ iOS UI/Inbox.swift `medicationChanges`. */
function medicationChanges(target: Supplement, body: SupplementUpdateBody): Changes<SupplementUpdateBody> {
  const changes = changedFields(supplementAsEdited(target), body);
  // `timing` against the record as stored: the one-field change set of the body's `timing`.
  return "schedule" in changes ? { ...changes, ...changedFields(target, { timing: body.timing }) } : changes;
}

function summary(d: RecordDraft): string {
  switch (d.kind) {
    case "appointment":
      return join([formatDate(d.body.date), d.body.time && formatClock(d.body.time), d.body.title, d.body.location]);
    case "claim":
      return d.op === "create"
        ? join(claimPieces(d.body))
        : changeLine(claimLabel(d.target), claimPieces(overlay(d.target, d.changes)), claimPieces(d.target));
    case "expense":
      return d.op === "create"
        ? join(expensePieces(d.body))
        : changeLine(expenseLabel(d.target), expensePieces(overlay(d.target, d.changes)), expensePieces(d.target));
    case "medication":
      return d.op === "create"
        ? join(medicationPieces(d.body))
        : changeLine(d.target.name, medicationPieces(overlay(d.target, d.changes)), medicationPieces(d.target));
  }
}

/** The email's own date as an ISO day in the account's zone — the one content prefill. */
const emailDay = (item: InboxItemDetail) =>
  isoDateInZone(item.sent_at ?? item.received_at, effectiveTimeZone()) ?? today();

/**
 * "Add to your records": appointments, insurance claims, expenses and medications to save with this filing. Each
 * record is collected by its canonical editor in draft mode — nothing is written until File. The
 * Add menu offers what the server advertises (`can_add`) AND the user's composed flags; the
 * section shows while that menu offers something or drafts exist.
 * Its copy and rules are the lib/inbox.ts twins; the mobile sections are Android
 * ui/InboxScreen.kt and iOS Screens/InboxScreen.swift.
 */
export function RecordDrafts({
  familyId,
  item,
  members,
  memberId,
  keepEmail,
  includedParts,
  private: priv,
  drafts,
  onChange,
}: {
  familyId: string;
  item: InboxItemDetail;
  members: Member[];
  /** The filing person ("File to"): records are theirs, and the pickers list their records. */
  memberId: string;
  keepEmail: boolean;
  /** The kept attachments being filed, in the item's order — what a claim or expense can link. */
  includedParts: { part_id: string; filename: string }[];
  /** While the filing is private the drafts stay but nothing can change. */
  private: boolean;
  drafts: RecordDraft[];
  onChange: (drafts: RecordDraft[]) => void;
}) {
  const flag = useFeatureFlags();
  const menu = recordMenuItems(item.can_add ?? [], (kind) => flag(kind === "medication" ? "medications" : "insurance"));
  const [picking, setPicking] = useState<PickerKind | null>(null);
  const [editing, setEditing] = useState<Fresh | RecordDraft | null>(null);
  const addButton = useRef<HTMLButtonElement>(null);
  // Where a removed card's focus goes when there is no Add button to go to.
  const heading = useRef<HTMLHeadingElement>(null);
  // The editors and pickers open with no trigger of their own, so Radix has nowhere to return
  // focus to on close: hand it back to the Add button or the card's Edit button that opened them.
  const returnFocus = useRef<HTMLElement | null>(null);

  // Read lazily, only for an open picker or the editor that needs the list — never to show the
  // form. The insurance keys are the Insurance page's, so that cache is shared. The medications
  // get their own key: the Medications page caches inactive ones under ["supplements", fid,
  // person, "medication"].
  const policies = useQuery({
    queryKey: ["insurance", familyId],
    queryFn: ({ signal }) => historyWindow((page) => api.listInsurancePolicies(familyId, undefined, page), signal),
    select: (history) => history.items,
    enabled: editing?.kind === "claim" || editing?.kind === "expense",
  });
  const claims = useQuery({
    queryKey: ["insurance-claims", familyId],
    queryFn: ({ signal }) => historyWindow((page) => api.listInsuranceClaims(familyId, undefined, page), signal),
    select: (history) => history.items,
    enabled: picking === "claim" || editing?.kind === "expense",
  });
  const expenses = useQuery({
    queryKey: ["medical-expenses", familyId],
    queryFn: ({ signal }) => historyWindow((page) => api.listMedicalExpenses(familyId, undefined, page), signal),
    select: (history) => history.items,
    enabled: picking === "expense",
  });
  const medications = useQuery({
    queryKey: ["supplements", familyId, memberId, "inbox-medications"],
    queryFn: () => api.listSupplements(familyId, { member_id: memberId, kind: "medication" }),
    enabled: picking === "medication",
  });

  // A filing that turns private under an open picker or editor — only a re-read can do that, the
  // dialogs are modal — closes it rather than hiding it, so nothing reopens by itself once private
  // is off: Android and iOS close theirs too. Its opener is disabled now, so focus stays in the
  // section.
  const dialogOpen = picking !== null || editing !== null;
  useEffect(() => {
    if (!priv || !dialogOpen) return;
    setPicking(null);
    setEditing(null);
    requestAnimationFrame(() => heading.current?.focus());
  }, [priv, dialogOpen]);

  // The section stays while drafts exist, even with nothing left to offer: a draft that
  // will be sent is never out of sight.
  if (menu.length === 0 && drafts.length === 0) return null;

  const includedIds = includedParts.map((p) => p.part_id);
  const name = members.find((m) => m.id === memberId)?.display_name ?? "";
  const restoreFocus = () => {
    const opener = returnFocus.current;
    requestAnimationFrame(() => opener?.focus());
  };
  const start = (choice: RecordMenuItem) => {
    returnFocus.current = addButton.current;
    if (choice.op === "update" && choice.kind !== "appointment") setPicking(choice.kind);
    else setEditing({ kind: choice.kind, op: "create" });
  };
  const closePicker = () => {
    setPicking(null);
    restoreFocus();
  };
  const closeEditor = () => {
    setEditing(null);
    restoreFocus();
  };
  const commit = (draft: RecordDraft) =>
    onChange(
      drafts.some((d) => d.key === draft.key)
        ? drafts.map((d) => (d.key === draft.key ? draft : d))
        : [...drafts, draft],
    );

  // A claim or expense editor opens only once the lists its fields offer are known — an
  // empty Policy list would read as "no policies". Until then the canonical ListsWaitDialog, under
  // the draft's title, waits or says which lists didn't load. Known is `readState`'s: a failed
  // re-read keeps the last lists, so it never swaps an open editor out.
  const listsWait = (e: Fresh | RecordDraft, subject: string, lists: readonly ListQuery[]) => (
    <ListsWaitDialog title={recordDraftTitle(e.kind, e.op)} subject={subject} lists={lists} onClose={closeEditor} />
  );

  const editor = (e: Fresh | RecordDraft) => {
    const open = { hideTrigger: true, open: true, onOpenChange: (o: boolean) => !o && closeEditor() };
    const key = () => ("key" in e ? e.key : newKey());
    const file = "file" in e ? e.file : undefined;
    // An update reopens on its record with the saved change laid over it; every save — the first
    // and each one after — is compared with the record as picked, and only what differs is kept
    // (`changedFields`).
    const saved = "changes" in e ? e.changes : undefined;
    switch (e.kind) {
      case "appointment": {
        const body = "body" in e ? e.body : undefined;
        return (
          <AddEventDialog
            familyId={familyId}
            members={members}
            {...open}
            draft={{
              member_id: memberId,
              scheduled_for: body?.date ?? "",
              scheduled_time: body?.time ?? null,
              title: body?.title ?? null,
              location: body?.location ?? null,
            }}
            onSubmitDraft={(d) =>
              commit({
                key: key(),
                kind: "appointment",
                op: "create",
                body: { date: d.scheduled_for, time: d.scheduled_time, title: d.title ?? "", location: d.location },
              })
            }
          />
        );
      }
      case "claim": {
        const knownPolicies = readState(policies);
        if (knownPolicies.state !== "known") return listsWait(e, "your insurance policies", [policies]);
        return e.op === "update" ? (
          <InsuranceClaimDialog
            familyId={familyId}
            policies={knownPolicies.value}
            {...open}
            existing={overlay(e.target, saved)}
            onSubmitDraft={(body) =>
              commit({ key: key(), kind: "claim", op: "update", target: e.target, file, changes: changedFields(e.target, body) })
            }
          />
        ) : (
          <InsuranceClaimDialog
            familyId={familyId}
            policies={knownPolicies.value}
            {...open}
            draft={"body" in e ? e.body : undefined}
            // A new claim always carries its status: the create half of the dialog's union.
            onSubmitDraft={(body) =>
              commit({ key: key(), kind: "claim", op: "create", file, body: body as Schemas["InsuranceClaimCreate"] })
            }
          />
        );
      }
      case "expense": {
        const knownPolicies = readState(policies);
        const knownClaims = readState(claims);
        if (knownPolicies.state !== "known" || knownClaims.state !== "known") {
          return listsWait(e, "your insurance policies and claims", [policies, claims]);
        }
        return e.op === "update" ? (
          <MedicalExpenseDialog
            familyId={familyId}
            policies={knownPolicies.value}
            claims={knownClaims.value}
            {...open}
            existing={overlay(e.target, saved)}
            onSubmitDraft={(body) =>
              commit({ key: key(), kind: "expense", op: "update", target: e.target, file, changes: changedFields(e.target, body) })
            }
          />
        ) : (
          <MedicalExpenseDialog
            familyId={familyId}
            policies={knownPolicies.value}
            claims={knownClaims.value}
            {...open}
            draft={"body" in e ? e.body : { expense_date: emailDay(item) }}
            // A new expense always carries its amount, category, date and reimbursable flag.
            onSubmitDraft={(body) =>
              commit({ key: key(), kind: "expense", op: "create", file, body: body as Schemas["MedicalExpenseCreate"] })
            }
          />
        );
      }
      case "medication":
        return e.op === "update" ? (
          <AddSupplementDialog
            familyId={familyId}
            memberId={memberId}
            {...open}
            supplement={overlay(e.target, saved)}
            onSubmitDraft={(body: SupplementUpdateBody) =>
              commit({ key: key(), kind: "medication", op: "update", target: e.target, changes: medicationChanges(e.target, body) })
            }
          />
        ) : (
          // In draft mode the dialog adds a medication that is never private.
          <AddSupplementDialog
            familyId={familyId}
            memberId={memberId}
            kind="medication"
            {...open}
            draft={"body" in e ? e.body : undefined}
            onSubmitDraft={(body) => commit({ key: key(), kind: "medication", op: "create", body })}
          />
        );
    }
  };

  const picker = (kind: PickerKind) => {
    // The records an update may name: a claim or expense of the person's or the family's, a
    // medication of the person's own.
    const theirs = (r: { member_id: string | null }) => updateTargetFits(kind, r.member_id, memberId);
    let query;
    let rows: PickerRow[] | undefined;
    // The Inbox never changes a private medication: its email would be filed as not private.
    let privateLeftOut = false;
    switch (kind) {
      case "claim":
        query = claims;
        rows = claims.data?.filter(theirs).map((c) => ({
          id: c.id,
          label: claimLabel(c),
          meta: join([
            claimStatusLabel(c.status),
            c.service_date && formatDate(c.service_date),
            c.claim_number && `#${c.claim_number}`,
            c.billed_amount != null && `Billed ${formatMoney(c.billed_amount, c.currency)}`,
          ]),
          open: { kind: "claim", op: "update", target: c },
        }));
        break;
      case "expense":
        query = expenses;
        rows = expenses.data?.filter(theirs).map((x) => ({
          id: x.id,
          label: expenseLabel(x),
          meta: join([expenseCategoryLabel(x.category), formatDate(x.expense_date), x.paid_to]),
          open: { kind: "expense", op: "update", target: x },
        }));
        break;
      case "medication": {
        query = medications;
        const own = medications.data?.filter(theirs);
        privateLeftOut = !!own?.some((s) => s.exclude_from_processing);
        rows = own
          ?.filter((s) => !s.exclude_from_processing)
          .map((s) => ({
            id: s.id,
            label: s.name,
            // The Medications page row's own line.
            meta: supplementSummary(s, today()),
            open: { kind: "medication", op: "update", target: s },
          }));
        break;
      }
    }
    return (
      <Dialog open onOpenChange={(o) => !o && closePicker()}>
        <DialogContent aria-describedby={undefined}>
          <DialogHeader>
            <DialogTitle>{pickerTitle(kind)}</DialogTitle>
          </DialogHeader>
          {rows ? (
            <>
              {rows.length === 0 ? (
                <p className="text-sm text-muted-foreground">{pickerEmpty(kind, name)}</p>
              ) : (
                <DividedList>
                  {rows.map((row) => (
                    <ListRow
                      key={row.id}
                      title={row.label}
                      subtitle={row.meta || undefined}
                      // The whole line tells two records apart: wrap it rather than cut it off.
                      wrap
                      onClick={() => {
                        setPicking(null);
                        setEditing(row.open);
                      }}
                    />
                  ))}
                </DividedList>
              )}
              {privateLeftOut && <p className="text-xs text-muted-foreground">{PRIVATE_MEDICATIONS_NOTE}</p>}
            </>
          ) : query.isError ? (
            <LoadError
              title={sectionReadError(`${pickerNoun(kind)} for ${name}`)}
              onRetry={() => void query.refetch()}
              retrying={query.isFetching}
            />
          ) : (
            <div className="flex justify-center py-6">
              <Spinner />
            </div>
          )}
        </DialogContent>
      </Dialog>
    );
  };

  return (
    <section aria-labelledby={`${item.id}-records`}>
      <div className="mb-2 flex items-start justify-between gap-3">
        <div>
          <h3 ref={heading} id={`${item.id}-records`} tabIndex={-1} className="text-sm font-semibold">
            {RECORDS_HEADING}
          </h3>
          <p className="text-xs text-muted-foreground">{RECORDS_HINT}</p>
        </div>
        {menu.length > 0 && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              {/* Waits for "File to": the records are that person's, and so are the pickers' lists. */}
              <Button
                ref={addButton}
                type="button"
                variant="outline"
                size="sm"
                aria-label={RECORDS_HEADING}
                disabled={priv || !memberId}
              >
                <Plus /> {RECORDS_ADD}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {menu.map((choice) => (
                <DropdownMenuItem key={`${choice.kind}-${choice.op}`} onSelect={() => start(choice)}>
                  {choice.label}
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
      {priv && <p className="mb-2 text-xs text-muted-foreground">{PRIVATE_RECORDS_NOTE}</p>}
      {drafts.length > 0 && (
        <div className="space-y-2">
          {drafts.map((d) => {
            const title = recordDraftTitle(d.kind, d.op);
            const line = summary(d);
            const id = `${item.id}-${d.key}`;
            const fileId = `${id}-file`;
            // An update the server would refuse holds File (InboxItemView) and says why: its record
            // isn't the "File to" person's, or it changes nothing and links no file.
            // The user removes or edits the card, or switches back; nothing is dropped for them.
            const fits = draftFits(d, memberId);
            const nothing = draftChangesNothing(d, keepEmail, includedIds);
            // A group named by its card, so two cards' "Linked file" selects are told apart.
            const labelledBy = [`${id}-title`, line && `${id}-summary`, !fits && `${id}-other`, nothing && `${id}-nothing`]
              .filter(Boolean)
              .join(" ");
            return (
              <div key={d.key} role="group" aria-labelledby={labelledBy} className="rounded-xl border border-border p-3">
                <div className="flex items-start gap-2">
                  <div className="min-w-0 flex-1">
                    <p id={`${id}-title`} className="text-sm font-semibold">
                      {title}
                    </p>
                    {line && (
                      <p id={`${id}-summary`} className="text-[12.5px] text-muted-foreground">
                        {line}
                      </p>
                    )}
                    {!fits && (
                      <div id={`${id}-other`} className="mt-1">
                        <FormError message={RECORD_OTHER_PERSON} />
                      </div>
                    )}
                    {nothing && (
                      <div id={`${id}-nothing`} className="mt-1">
                        <FormError message={NOTHING_TO_CHANGE} />
                      </div>
                    )}
                  </div>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={draftEditLabel(title)}
                    disabled={priv}
                    onClick={(ev) => {
                      returnFocus.current = ev.currentTarget;
                      setEditing(d);
                    }}
                  >
                    <Pencil />
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={draftRemoveLabel(title)}
                    disabled={priv}
                    onClick={() => {
                      onChange(drafts.filter((x) => x.key !== d.key));
                      // This button goes with its card; the heading stands in when no Add is offered.
                      (addButton.current ?? heading.current)?.focus();
                    }}
                  >
                    <Trash2 />
                  </Button>
                </div>
                {(d.kind === "claim" || d.kind === "expense") && (
                  <div className="mt-2">
                    <Field label={LINKED_FILE_LABEL} htmlFor={fileId}>
                      <Select
                        id={fileId}
                        value={effectiveLinkedFile(d.file, keepEmail, includedIds) ?? NO_FILE}
                        disabled={priv}
                        onChange={(ev) =>
                          onChange(drafts.map((x) => (x.key === d.key ? { ...d, file: ev.target.value } : x)))
                        }
                      >
                        {keepEmail && <option value="email">{EMAIL_FILE_LABEL}</option>}
                        {includedParts.map((p) => (
                          <option key={p.part_id} value={p.part_id}>
                            {p.filename}
                          </option>
                        ))}
                        {/* On an update, no new file keeps the record's own link. */}
                        <option value={NO_FILE}>
                          {noFileLabel(d.op === "update", d.op === "update" && !!d.target.document_id)}
                        </option>
                      </Select>
                    </Field>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
      {!priv && picking && picker(picking)}
      {!priv && editing && editor(editing)}
    </section>
  );
}
