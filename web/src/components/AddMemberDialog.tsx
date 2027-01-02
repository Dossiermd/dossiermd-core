import { useQuery, useQueryClient } from "@tanstack/react-query";
import { UserPlus } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { BirthDateField } from "@/components/BirthDateField";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Field } from "@/components/ui/label";
import { Input, Select } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { api, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { useAuth } from "@/providers/AuthProvider";
import { deceasedMinFor, lifeDatesProblem } from "@/lib/lifeDates";
import { today } from "@/lib/utils";
import { createOutcomeUnknown } from "@/lib/idempotency";
import {
  newMemberRelationship,
  NO_RELATIONSHIP,
  NO_RELATIONSHIP_LABEL,
  parentIdsOf,
  relationshipRefusal,
  RELATION_OPTIONS,
  RELATIONSHIP_ANCHOR_PLACEHOLDER,
  RELATIONSHIP_PLACEHOLDER,
  relationshipChoiceReady,
  relationshipPreview,
  siblingIdsOf,
  UNSELECTED_RELATIONSHIP,
} from "@/lib/relationships";
import type { BiologicalSex, Member } from "@/lib/types";

const MANAGED_ACK_KEY = "mm.managedPersonAck";

/** Whether this device remembers the acknowledgment. Blocked site data throws: ask again. */
function readManagedAck(): boolean {
  try {
    return localStorage.getItem(MANAGED_ACK_KEY) === "1";
  } catch {
    return false;
  }
}

const SEXES: [BiologicalSex, string][] = [
  ["female", "Female"], ["male", "Male"], ["intersex", "Intersex"], ["unknown", "Unknown"],
];

export function AddMemberDialog({
  familyId,
  members = [],
  trigger,
  onCreated,
  open: controlledOpen,
  onOpenChange,
  hideTrigger = false,
  defaultAnchorId,
  title = "Add a person",
  submitLabel = "Add person",
}: {
  familyId: string;
  members?: Member[];
  /** Replaces the default "Add person" button (e.g. an inline link in another flow). */
  trigger?: ReactNode;
  /** Called with the new member after creation — lets a host flow auto-select it. */
  onCreated?: (member: Member) => void;
  /** Optional controlled-open — lets a host (e.g. a help-center "Add a person" action,
   *  via a `?do=add-person` deep link) open this same dialog programmatically. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** Render no trigger at all — for a host (e.g. the header quick-add) that owns the
   *  open state entirely and supplies no button. */
  hideTrigger?: boolean;
  /** Preselect who the new person is related to ("Of") — only when that id is on the current
   *  roster; never preselects a relationship. */
  defaultAnchorId?: string;
  /** The dialog title and submit label — a host flow (family-history capture) names its step. */
  title?: string;
  submitLabel?: string;
}) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const epoch = sessionEpoch();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const [internalOpen, setInternalOpen] = useState(controlledOpen ?? false);
  const open = internalOpen;
  const setOpen = (next: boolean) => { setInternalOpen(next); onOpenChange?.(next); };
  // Counts form resets: a new entry gets a fresh birth-date field, so the date it remembers for
  // one person never comes back for the next.
  const [entry, setEntry] = useState(0);
  const [name, setName] = useState("");
  // UNSELECTED_RELATIONSHIP until the person picks; NO_RELATIONSHIP is a deliberate no-edge
  // choice — there is no silent first-option default.
  const [relationLabel, setRelationLabel] = useState(UNSELECTED_RELATIONSHIP);
  // With several people nobody is preselected as "Of" unless the host anchors a roster member
  // (resolvedTargetId below).
  const initialAnchor =
    defaultAnchorId && members.some((m) => m.id === defaultAnchorId) ? defaultAnchorId : "";
  const [targetId, setTargetId] = useState(initialAnchor);
  const [sex, setSex] = useState<BiologicalSex | "">("");
  const [birthDate, setBirthDate] = useState("");
  const [birthYear, setBirthYear] = useState("");
  // "Unknown" birth: this dialog only creates people WITHOUT a login, so a relative
  // nobody knows the birth of can be added — but only as an explicit choice, never by leaving
  // the field blank, so inventing a year is never the easiest way through.
  const [birthUnknown, setBirthUnknown] = useState(false);
  const [deceased, setDeceased] = useState(false);
  const [deceasedOn, setDeceasedOn] = useState("");
  const [deceasedApprox, setDeceasedApprox] = useState(false);
  // Cause of death — captured inline for a person added as deceased; stored server-side as
  // a (by default hereditary) condition record.
  const [cause, setCause] = useState("");
  const [causeHereditary, setCauseHereditary] = useState(true);
  const [shareParents, setShareParents] = useState(true); // keep full siblings consistent
  const [biological, setBiological] = useState(true); // off = adoptive/step relation
  // One-time acknowledgment that you're recording a third party's health data. Gated only
  // until the user accepts it once (remembered per-device); after that it's silent.
  const [managedAcked, setManagedAcked] = useState(readManagedAck);
  const [ackChecked, setAckChecked] = useState(false);
  const option = RELATION_OPTIONS.find((o) => o.label === relationLabel);
  // Say what's impossible before submit — the server refuses the same dates (a 422); this is
  // the assist, not the guard.
  const problem = lifeDatesProblem({
    birthDate,
    birthYear,
    deceased,
    deceasedOn,
    deceasedApproximate: deceasedApprox,
    today: today(),
  });
  const deceasedMin = deceasedMinFor({ birthDate, birthYear, deceasedApproximate: deceasedApprox });
  // Only a member of the current roster counts (a host anchor may arrive after first render).
  const resolvedTargetId = members.some((m) => m.id === targetId)
    ? targetId
    : defaultAnchorId && members.some((m) => m.id === defaultAnchorId) ? defaultAnchorId
      // The only person is the only possible answer; with several, nobody is chosen for you.
      : targetId === "" && members.length === 1 ? members[0].id : "";
  const target = members.find((m) => m.id === resolvedTargetId);

  // Existing relationships, to preview who "share parents" will also touch.
  const rels = useQuery({
    queryKey: ["relationships", familyId],
    queryFn: () => api.listRelationships(familyId),
    enabled: !!familyId,
  });
  const nameOf = (id: string) => members.find((m) => m.id === id)?.display_name;
  // When set, adding this relation also maintains shared parentage (see the
  // backend rule): a new sibling becomes a child of the target's parents; a new
  // parent becomes a parent of the target's siblings.
  const propagation = (() => {
    if (!option || !target) return null;
    const list = rels.data ?? [];
    if (option.relation === "sibling") {
      const ids = parentIdsOf(list, resolvedTargetId);
      // The server shares no parents when more than two are recorded. The switch still says
      // full or half, whatever is recorded.
      const names = ids.length > 2 ? [] : ids.map(nameOf).filter(Boolean) as string[];
      return { kind: "parents" as const, names };
    }
    if (option.relation === "parent" && (option.newIsParent ?? true)) {
      const names = siblingIdsOf(list, resolvedTargetId).map(nameOf).filter(Boolean) as string[];
      return names.length ? { kind: "siblings" as const, names } : null;
    }
    return null;
  })();

  const reset = () => {
    setEntry((n) => n + 1);
    setName("");
    setRelationLabel(UNSELECTED_RELATIONSHIP);
    setTargetId(initialAnchor);
    setSex("");
    setBirthDate("");
    setBirthYear("");
    setBirthUnknown(false);
    setDeceased(false);
    setDeceasedOn("");
    setDeceasedApprox(false);
    setCause("");
    setCauseHereditary(true);
    setShareParents(true);
    setBiological(true);
    setAckChecked(false);
  };

  const onRelationChange = (label: string) => {
    setRelationLabel(label);
    // Keep the person shown: a live update to the roster must not take back a default.
    setTargetId(resolvedTargetId);
    // Pre-select sex at birth from a gendered term (Father→male, Mother→female…).
    const opt = RELATION_OPTIONS.find((o) => o.label === label);
    if (opt?.sex) setSex(opt.sex);
  };

  // Human label stored on the person, e.g. "Father" (of you) or "Father of Jane".
  const derivedLabel = () => {
    if (!option) return null;
    if (!target || target.is_self) return option.label;
    return `${option.label} of ${target.display_name}`;
  };

  const buildBody = (): Parameters<typeof api.createMember>[1] => (
        {
          display_name: name,
          relationship_label: derivedLabel(),
          sex: sex || null,
          birth_date: birthDate || null,
          // Year-only members carry just birth_year; an exact DOB derives it in BirthDateField.
          birth_year: birthYear ? Number(birthYear) : null,
          is_deceased: deceased,
          deceased_on: deceased && deceasedOn ? deceasedOn : null,
          deceased_on_approximate: deceased && !!deceasedOn && deceasedApprox,
          // Record the cause of death (as a condition) when adding someone already deceased.
          ...(deceased && cause.trim()
            ? { cause_of_death: cause.trim(), cause_of_death_hereditary: causeHereditary }
            : {}),
          ...(option && resolvedTargetId
            ? {
                relationship: newMemberRelationship(option, resolvedTargetId, {
                  shareParents,
                  biological,
                }),
              }
            : {}),
        }
  );
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  // The attempt that went unanswered at least once: a later refusal doesn't prove it saved nothing.
  const unanswered = useRef<string | null>(null);
  const write = useFormWrite<Parameters<typeof api.createMember>[1], Member>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: "", endpoint: "members" },
    send: async (snapshot) => {
      try {
        return { outcome: "confirmed", result: await api.createMember(
          snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key },
        ) };
      } catch (err) {
        if (createOutcomeUnknown(err)) unanswered.current = snapshot.key;
        // The dialog went with its page while this was on the wire: nobody is left to show the
        // error, so say it here (never to whoever signed in since).
        if (!mounted.current && snapshot.owner.epoch === sessionEpoch()) {
          toast.error(unanswered.current === snapshot.key
            ? `We couldn't confirm whether ${snapshot.body.display_name} was added. Check your people before adding them again.`
            : `${snapshot.body.display_name} wasn't added. Open "Add person" to try again.`);
        }
        throw err;
      }
    },
    failureMessage: relationshipRefusal,
    onAcknowledged: (ack, snapshot) => {
      if (ack.outcome !== "confirmed") return;
      const created = ack.result;
      // A replay returns the person the lost attempt made, whom SSE or a reconnect refetch has
      // usually listed already — append only someone new, or they show twice under one key.
      qc.setQueryData<Member[]>(["members", familyId], (old) =>
        !old ? [created] : old.some((m) => m.id === created.id) ? old : [...old, created],
      );
      qc.invalidateQueries({ queryKey: ["members", familyId] });
      qc.invalidateQueries({ queryKey: ["tree", familyId] });
      qc.invalidateQueries({ queryKey: ["connected-tree", familyId] });
      qc.invalidateQueries({ queryKey: ["hereditary-risk", familyId] });
      qc.invalidateQueries({ queryKey: ["relationships", familyId] });
      // A cause-of-death condition record may have been created — refresh records views.
      if (snapshot.body.cause_of_death) qc.invalidateQueries({ queryKey: ["records", familyId] });
      toast.success(`${snapshot.body.display_name} added`);
      // Remember the third-party acknowledgment so it's a one-time gate, not per-add. The
      // person is already saved: a throw here (storage full or refused) would flip the mutation
      // to its error state and show "nothing was saved" — and a retry would add them twice.
      try {
        localStorage.setItem(MANAGED_ACK_KEY, "1");
      } catch {
        // Not remembered on this device; the gate simply asks again next time.
      }
      setManagedAcked(true);
      onCreated?.(created);
      setOpen(false);
      reset();
    },
  });
  const scope = [familyId, user?.id, epoch, ""].join(":");
  const previousScope = useRef(scope);
  useEffect(() => {
    if (previousScope.current === scope) return;
    previousScope.current = scope;
    reset();
    setConfirmLeave(false);
    setReviewed(false);
    // Session/subject teardown clears editor fields as well as the canonical attempt.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [familyId, user?.id, epoch, ""]);
  useEffect(() => {
    const clear = () => { reset(); setConfirmLeave(false); setReviewed(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (!write.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [write.snapshot]);
  const requestOpen = (next: boolean) => {
    if (!next && write.unconfirmed) { setConfirmLeave(true); return; }
    setOpen(next);
    if (!next && !write.snapshot) { write.clear(); reset(); setReviewed(false); }
  };

  useEffect(() => {
    if (controlledOpen !== undefined && controlledOpen !== open) requestOpen(controlledOpen);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [controlledOpen]);

  return (
    <>
    <Dialog open={open} onOpenChange={requestOpen}>
      {!hideTrigger && (
        <DialogTrigger asChild>
          {trigger ?? (
            <Button>
              <UserPlus /> Add person
            </Button>
          )}
        </DialogTrigger>
      )}
      <DialogContent busy={write.busy}>
        <form aria-describedby={write.error ? "member-write-error" : undefined}
          onSubmit={(e) => {
            e.preventDefault();
            if (write.editsLocked) return;
            const body = buildBody();
            write.correct(body);
            void write.submit(body);
          }}
        >
          <DialogHeader>
            <DialogTitle>{title}</DialogTitle>
            <DialogDescription>
              Anyone whose health you want to track. Relate them to anyone already here — e.g. your
              partner’s parents — not just to you.
            </DialogDescription>
          </DialogHeader>
          <div className="mt-4 space-y-4">
            <fieldset disabled={write.editsLocked} className="space-y-4">
            {members.length > 0 && (
              <div className="grid grid-cols-2 gap-3">
                <Field label="Relationship" htmlFor="m-rel">
                  <Select id="m-rel" value={relationLabel} onChange={(e) => onRelationChange(e.target.value)}>
                    <option value={UNSELECTED_RELATIONSHIP} disabled>
                      {RELATIONSHIP_PLACEHOLDER}
                    </option>
                    {RELATION_OPTIONS.map((o) => (
                      <option key={o.label} value={o.label}>
                        {o.label}
                      </option>
                    ))}
                    <option value={NO_RELATIONSHIP}>{NO_RELATIONSHIP_LABEL}</option>
                  </Select>
                </Field>
                <Field label="Of" htmlFor="m-target" hint="Who they’re related to.">
                  <Select
                    id="m-target"
                    value={resolvedTargetId}
                    onChange={(e) => setTargetId(e.target.value)}
                    disabled={relationLabel === NO_RELATIONSHIP}
                  >
                    <option value="" disabled>
                      {RELATIONSHIP_ANCHOR_PLACEHOLDER}
                    </option>
                    {members.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.display_name}
                        {m.is_self ? " (you)" : ""}
                      </option>
                    ))}
                  </Select>
                </Field>
              </div>
            )}
            {((option && target) || relationLabel === NO_RELATIONSHIP) && (
              <p className="rounded-md border border-primary/30 bg-primary/10 p-3 text-sm font-medium">
                {relationshipPreview(
                  name,
                  relationLabel,
                  target?.display_name ?? "",
                  target?.is_self ?? false,
                )}
              </p>
            )}

            <Field label="Name" htmlFor="m-name">
              <Input id="m-name" required value={name} onChange={(e) => setName(e.target.value)} />
            </Field>

            {propagation && (
              <div className="rounded-md border bg-muted p-3">
                <div className="flex items-center justify-between gap-3">
                  <label htmlFor="m-share" className="text-sm font-medium">
                    {propagation.kind === "parents"
                      ? propagation.names.length ? `Also a child of ${propagation.names.join(" & ")}` : "Full sibling"
                      : `Also a parent of ${propagation.names.join(", ")}`}
                  </label>
                  <Switch id="m-share" checked={shareParents} onCheckedChange={setShareParents} />
                </div>
                <p className="mt-1 text-xs text-muted-foreground">
                  {propagation.kind === "parents"
                    ? "Full siblings share parents. Turn off for a half- or step-sibling — they’ll be recorded as one, so parents you add later skip them too."
                    : "Full siblings share a parent. Turn off if some are half-siblings."}
                </p>
              </div>
            )}

            {option && option.relation !== "partner" && (
              <div className="rounded-md border bg-muted p-3">
                <div className="flex items-center justify-between gap-3">
                  <label htmlFor="m-biological" className="text-sm font-medium">
                    Biological relative
                  </label>
                  <Switch id="m-biological" checked={biological} onCheckedChange={setBiological} />
                </div>
                <p className="mt-1 text-xs text-muted-foreground">
                  Turn off for an adoptive, step, or social relation — it shows in the tree but is
                  excluded from hereditary insights.
                </p>
              </div>
            )}

            <BirthDateField
              key={entry}
              birthDate={birthDate}
              birthYear={birthYear}
              deceased={deceased}
              allowUnknown
              unknown={birthUnknown}
              onChange={(v) => {
                setBirthDate(v.birthDate);
                setBirthYear(v.birthYear);
                setBirthUnknown(v.unknown);
              }}
              required
              hint="Powers age & growth charts. For an older relative, switch to “Year only”."
            />
            <fieldset className="space-y-1.5">
              <legend className="text-sm font-medium">Sex at birth</legend>
              <div className="flex flex-wrap gap-2">
                {SEXES.map(([value, label]) => (
                  <label key={value} className="relative flex min-h-9 cursor-pointer items-center rounded-full border px-4 text-sm has-[:checked]:border-primary has-[:checked]:bg-accent has-[:checked]:font-semibold has-[:disabled]:opacity-50 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring">
                    <input type="radio" name="m-sex" value={value} checked={sex === value}
                      onChange={() => setSex(value)} className="absolute inset-0 cursor-pointer opacity-0" />
                    {label}
                  </label>
                ))}
              </div>
              <p className="text-xs text-muted-foreground">
                Gates features like cycle &amp; growth.{option?.sex && option.sex === sex ? " Pre-filled from the relationship." : ""}
              </p>
            </fieldset>
            <div className="flex items-center justify-between">
              <label htmlFor="m-deceased" className="text-sm font-medium">
                Deceased
              </label>
              <Switch id="m-deceased" checked={deceased} onCheckedChange={setDeceased} />
            </div>
            {deceased && (
              <>
                <Field label="Date of passing" htmlFor="m-deceased-on" hint="Optional — shows a 1941–2025 lifespan on their profile.">
                  <Input
                    id="m-deceased-on"
                    type="date"
                    min={deceasedMin}
                    max={today()}
                    value={deceasedOn}
                    onChange={(e) => setDeceasedOn(e.target.value)}
                  />
                </Field>
                {deceasedOn && (
                  <div className="-mt-1 flex items-center gap-2">
                    <Switch
                      id="m-deceased-approx"
                      checked={deceasedApprox}
                      onCheckedChange={setDeceasedApprox}
                    />
                    <label htmlFor="m-deceased-approx" className="text-sm text-muted-foreground">
                      Approximate date — I don't know the exact day
                    </label>
                  </div>
                )}
                <div className="space-y-3 rounded-md border bg-muted/40 p-3">
                  <Field
                    label="Cause of death"
                    htmlFor="m-cause"
                    hint="Optional — saved as a condition on their record. One of the most valuable pieces of family history you can keep."
                  >
                    <Input
                      id="m-cause"
                      value={cause}
                      onChange={(e) => setCause(e.target.value)}
                      placeholder="e.g. Heart attack, breast cancer, stroke"
                      maxLength={200}
                    />
                  </Field>
                  {cause.trim() && (
                    <div className="flex items-start justify-between gap-3">
                      <label htmlFor="m-cause-hereditary" className="text-sm font-medium">
                        Runs in the family
                        <span className="mt-0.5 block text-xs font-normal text-muted-foreground">
                          Count it toward relatives' hereditary risk.
                        </span>
                      </label>
                      <Switch
                        id="m-cause-hereditary"
                        checked={causeHereditary}
                        onCheckedChange={setCauseHereditary}
                        className="mt-0.5"
                      />
                    </div>
                  )}
                </div>
              </>
            )}

            {!managedAcked && (
              <label className="flex items-start gap-2 rounded-md border bg-muted/40 p-3 text-xs text-muted-foreground">
                <input
                  type="checkbox"
                  checked={ackChecked}
                  onChange={(e) => setAckChecked(e.target.checked)}
                  className="mt-0.5"
                />
                <span>
                  I'm recording health information about another person. I'm their parent or
                  guardian, have their consent, or it's family-history information it's appropriate
                  for me to keep.
                </span>
              </label>
            )}

            {/* BirthDateField already announces a wrong birth year inline (it does whenever
                no exact date backs the year) — don't say it twice. */}
            <FormError
              message={
                problem && !(problem.field === "birth_year" && !birthDate) ? problem.message : null
              }
            />
            </fieldset>
            <FormWriteError id="member-write-error" write={write} onRetry={write.retry} />
            {write.snapshot && !write.canRetry && !write.busy && <>
              <Button type="button" variant="outline" onClick={() => setReviewed(true)}>I've checked saved history</Button>
              {reviewed && <>
                <p>Starting a new entry could create a duplicate if the earlier save completed.</p>
                <Button type="button" onClick={() => { write.startNewAfterReview(); reset(); setReviewed(false); }}>Start a new entry</Button>
              </>}
            </>}


            <Button
              type="submit"
              className="w-full"
              disabled={
                write.editsLocked ||
                !name.trim() ||
                !sex ||
                (!birthDate && !birthYear && !birthUnknown) ||
                !!problem ||
                (members.length > 0 &&
                  !relationshipChoiceReady(relationLabel, resolvedTargetId, members.map((m) => m.id))) ||
                (!managedAcked && !ackChecked)
              }
            >
              {write.busy && <Spinner className="size-4 text-primary-foreground" />}
              {submitLabel}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => setOpen(false)} />
    </>
  );
}
