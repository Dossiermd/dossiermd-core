import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { sessionEpoch } from "@/lib/api";
import { useId } from "react";
import { useRef } from "react";
import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Mail, MapPin, Pencil, Phone, Stethoscope, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { PageHeader } from "@/components/PageHeader";
import { WriteGate } from "@/components/WriteGate";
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
import { BlurredPreview, LoadingScreen, PageSkeleton, Spinner } from "@/components/ui/feedback";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, SectionCard } from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryContinuation } from "@/components/HistoryContinuation";
import type { Schemas } from "@/lib/schema";
import type { MedicalRecord } from "@/lib/types";
import { useUnit } from "@/providers/UnitProvider";

type Provider = Schemas["CareProviderOut"];

/**
 * Care team directory — doctors, clinics, pharmacies. Name + specialty + contact
 * are Tier-1 (a specialty is a condition-class discriminator), so the specialty
 * grouping below happens client-side over the decrypted list; the server cannot
 * group or filter for us by design.
 */
export function CareTeamPage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const [confirm, setConfirm] = useState<Provider | null>(null);
  const [editing, setEditing] = useState<Provider | null>(null);
  const qc = useQueryClient();

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const providersKey = ["care-providers", familyId];
  const readProviders = (page: Parameters<typeof api.listCareProviders>[2]) => api.listCareProviders(familyId, undefined, page);
  const providers = useQuery({
    queryKey: providersKey,
    queryFn: ({ signal }) => historyWindow(readProviders, signal),
    enabled: !!familyId,
  });
  // Decrypted records power the "conditions this provider treats" links.
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId],
    queryFn: ({ signal }) => api.listRecords(familyId, undefined, signal),
    enabled: !!familyId,
  });
  const conditions = (records.data ?? []).filter((r) => r.record_type === "condition");
  const conditionTitle = (id: string) => conditions.find((r) => r.id === id)?.title;

  const del = useMutation({
    mutationFn: (id: string) => api.deleteCareProvider(familyId, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["care-providers", familyId] });
      toast.success("Provider removed");
    },
    onError: () => toast.error("Could not remove provider."),
  });

  if (!activeUnit) return <LoadingScreen />;

  const all = providers.data?.items ?? [];
  // Group by specialty (client-side — Tier-1). Un-specialised entries last.
  const groups = new Map<string, Provider[]>();
  for (const p of all) {
    const key = p.specialty?.trim() || "Other";
    groups.set(key, [...(groups.get(key) ?? []), p]);
  }
  const ordered = [...groups.entries()].sort(([a], [b]) =>
    a === "Other" ? 1 : b === "Other" ? -1 : a.localeCompare(b),
  );
  const memberName = (id: string | null | undefined) =>
    members.data?.find((m) => m.id === id)?.display_name;

  return (
    <div className="">
      <PageHeader
        title="Care team"
        description="Everyone who looks after your family — doctors, clinics, pharmacies — with their contact details in one place."
        actions={
          <WriteGate>
            <ProviderDialog familyId={familyId} conditions={conditions} />
          </WriteGate>
        }
      />

      {providers.isLoading ? (
        <PageSkeleton kind="list" rows={4} />
      ) : all.length === 0 ? (
        <BlurredPreview
          icon={<Stethoscope />}
          title="No providers yet"
          description="Add your GP, specialists and pharmacy so contact details are always at hand — and shareable in an emergency."
          sample="list"
        />
      ) : (
        <div className="space-y-4">
          {ordered.map(([specialty, list]) => (
            <SectionCard key={specialty} label={specialty}>
              <DividedList>
                {list.map((p) => (
                  <div key={p.id} className="flex items-start gap-3 py-3">
                    <GeneratedAvatar name={p.name} provider className="size-9 text-xs" decorative />
                    <div className="min-w-0 flex-1">
                      <p className="text-sm font-semibold text-ink-1">{p.name}</p>
                      <div className="mt-0.5 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-muted-foreground">
                        {p.phone && (
                          <a
                            href={`tel:${p.phone}`}
                            className="inline-flex items-center gap-1 hover:text-ink-1"
                          >
                            <Phone className="size-3" aria-hidden /> {p.phone}
                          </a>
                        )}
                        {p.email && (
                          <a
                            href={`mailto:${p.email}`}
                            className="inline-flex items-center gap-1 hover:text-ink-1"
                          >
                            <Mail className="size-3" aria-hidden /> {p.email}
                          </a>
                        )}
                        {p.address && (
                          <span className="inline-flex items-center gap-1">
                            <MapPin className="size-3" aria-hidden /> {p.address}
                          </span>
                        )}
                      </div>
                      {p.member_id && memberName(p.member_id) && (
                        <p className="mt-0.5 text-xs text-muted-foreground">
                          For {memberName(p.member_id)}
                        </p>
                      )}
                      {(p.record_ids ?? []).some((rid) => conditionTitle(rid)) && (
                        <p className="mt-0.5 text-xs text-muted-foreground">
                          Treats{" "}
                          {(p.record_ids ?? [])
                            .map((rid) => conditionTitle(rid))
                            .filter(Boolean)
                            .join(" · ")}
                        </p>
                      )}
                      {p.notes && <p className="mt-1 text-xs text-ink-2">{p.notes}</p>}
                    </div>
                    <WriteGate block>
                      <div className="flex shrink-0 gap-1">
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`Edit ${p.name}`}
                          onClick={() => setEditing(p)}
                        >
                          <Pencil />
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`Remove ${p.name}`}
                          onClick={() => setConfirm(p)}
                        >
                          <Trash2 />
                        </Button>
                      </div>
                    </WriteGate>
                  </div>
                ))}
              </DividedList>
            </SectionCard>
          ))}
          <HistoryContinuation queryKey={providersKey} history={providers.data} read={readProviders} />
        </div>
      )}

      {editing && (
        <ProviderDialog
          familyId={familyId}
          conditions={conditions}
          existing={editing}
          open
          onClose={() => setEditing(null)}
        />
      )}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Remove this provider?"
        description={confirm ? `${confirm.name} will be removed from your care team.` : ""}
        confirmLabel="Remove"
        onConfirm={() => {
          if (confirm) del.mutate(confirm.id);
          setConfirm(null);
        }}
      />
    </div>
  );
}

function ProviderDialog({
  familyId,
  conditions,
  existing,
  open: forcedOpen,
  onClose,
}: {
  familyId: string;
  conditions: MedicalRecord[];
  existing?: Provider;
  open?: boolean;
  onClose?: () => void;
}) {
  const [open, setOpen] = useState(forcedOpen ?? false);
  const [name, setName] = useState(existing?.name ?? "");
  const [specialty, setSpecialty] = useState(existing?.specialty ?? "");
  const [phone, setPhone] = useState(existing?.phone ?? "");
  const [email, setEmail] = useState(existing?.email ?? "");
  const [address, setAddress] = useState(existing?.address ?? "");
  const [notes, setNotes] = useState(existing?.notes ?? "");
  const [memberId, setMemberId] = useState(existing?.member_id ?? "");
  const [recordIds, setRecordIds] = useState<Set<string>>(
    () => new Set(existing?.record_ids ?? []),
  );
  const qc = useQueryClient();

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });

  const reset = () => {
    setName("");
    setSpecialty("");
    setPhone("");
    setEmail("");
    setAddress("");
    setNotes("");
    setMemberId("");
    setRecordIds(new Set());
  };

  const close = () => {
    if (save.isPending || write.busy) return;
    if (!existing && write.snapshot) { setConfirmLeave(true); return; }
    setOpen(false);
    onClose?.();
    // The add dialog stays mounted between opens — clear the last submission.
    if (!existing) reset();
  };

  const toggleRecord = (id: string) =>
    setRecordIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const { user } = useAuth();
  const epoch = sessionEpoch();
  const errorId = useId();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const buildBody = () => {
      const body = {
        member_id: memberId || null,
        name: name.trim(),
        specialty: specialty.trim() || (existing ? "" : null),
        phone: phone.trim() || (existing ? "" : null),
        email: email.trim() || (existing ? "" : null),
        address: address.trim() || (existing ? "" : null),
        notes: notes.trim() || (existing ? "" : null),
        record_ids: [...recordIds],
      };
      return body;
  };
  const saved = () => {
      qc.invalidateQueries({ queryKey: ["care-providers", familyId] });
      toast.success(existing ? "Provider updated" : "Provider added");
      setOpen(false); onClose?.(); if (!existing) reset();
  };
  const save = useMutation({
    mutationFn: () => api.updateCareProvider(familyId, existing!.id, buildBody()),
    onSuccess: saved,
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not save this provider. Your details are still here."),
  });
  const write = useFormWrite<Parameters<typeof api.createCareProvider>[1], Awaited<ReturnType<typeof api.createCareProvider>>>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: "", endpoint: "care-providers" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createCareProvider(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    failureMessage: (err) => err instanceof ApiError && err.status === 422 ? "Check the details you entered." : null,
    onAcknowledged: saved,
  });
  const submit = () => {
    if (existing) { save.mutate(); return; }
    const body = buildBody();
    if (write.phase === "failed" && !write.editsLocked) write.correct(body);
    void write.submit(body);
  };
  const scope = [familyId, user?.id, epoch, ""].join(":");
  const previousScope = useRef(scope);
  useEffect(() => {
    if (previousScope.current === scope) return;
    previousScope.current = scope; reset(); setConfirmLeave(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope]);
  useEffect(() => {
    const clear = () => { reset(); setConfirmLeave(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);


  const valid = name.trim() !== "";

  return (
    <>
    <Dialog open={open} onOpenChange={(o) => (o ? setOpen(true) : close())}>
      {!existing && (
        <DialogTrigger asChild>
          <Button>
            <Stethoscope /> Add provider
          </Button>
        </DialogTrigger>
      )}
      <DialogContent>
        <form aria-describedby={write.error ? errorId : undefined}
          onSubmit={(e) => {
            e.preventDefault();
            if (valid) submit();
          }}
        >
          <DialogHeader>
            <DialogTitle>{existing ? "Edit provider" : "Add a provider"}</DialogTitle>
            <DialogDescription>
              A doctor, clinic or pharmacy. Your medical data is encrypted with a key unique to your family.
            </DialogDescription>
          </DialogHeader>
          <fieldset disabled={!existing && write.editsLocked} className="mt-4 min-w-0 space-y-4">
            <Field label="Name" htmlFor="cp-name">
              <Input
                id="cp-name"
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="e.g. Dr Elena Marsh, Greenway Pharmacy"
              />
            </Field>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Specialty" htmlFor="cp-specialty" hint="Optional.">
                <Input
                  id="cp-specialty"
                  value={specialty}
                  onChange={(e) => setSpecialty(e.target.value)}
                  placeholder="e.g. General practice"
                />
              </Field>
              <Field label="Mainly for" htmlFor="cp-member" hint="Optional.">
                <Select
                  id="cp-member"
                  value={memberId}
                  onChange={(e) => setMemberId(e.target.value)}
                >
                  <option value="">Whole family</option>
                  {(members.data ?? []).map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.display_name}
                    </option>
                  ))}
                </Select>
              </Field>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Phone" htmlFor="cp-phone" hint="Optional.">
                <Input
                  id="cp-phone"
                  type="tel"
                  value={phone}
                  onChange={(e) => setPhone(e.target.value)}
                />
              </Field>
              <Field label="Email" htmlFor="cp-email" hint="Optional.">
                <Input
                  id="cp-email"
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </Field>
            </div>
            <Field label="Address" htmlFor="cp-address" hint="Optional.">
              <Input id="cp-address" value={address} onChange={(e) => setAddress(e.target.value)} />
            </Field>
            <Field label="Notes" htmlFor="cp-notes" hint="Optional — clinic hours, who to ask for.">
              <Textarea id="cp-notes" value={notes} onChange={(e) => setNotes(e.target.value)} />
            </Field>
            {conditions.length > 0 && (
              <div className="space-y-1.5">
                <p id="cp-linked-conditions" className="text-sm font-medium text-ink-1">
                  Linked conditions
                </p>
                <div
                  role="group"
                  aria-labelledby="cp-linked-conditions"
                  className="max-h-40 space-y-0.5 overflow-y-auto rounded-md border border-border p-1.5"
                >
                  {conditions.map((r) => (
                    <label
                      key={r.id}
                      className="flex cursor-pointer items-center gap-2 rounded px-1.5 py-1 text-sm hover:bg-muted"
                    >
                      <input
                        type="checkbox"
                        className="size-4 accent-primary"
                        checked={recordIds.has(r.id)}
                        onChange={() => toggleRecord(r.id)}
                      />
                      <span>
                        {r.title}
                        {members.data && members.data.length > 1 && (
                          <span className="text-muted-foreground">
                            {" "}
                            — {members.data.find((m) => m.id === r.member_id)?.display_name}
                          </span>
                        )}
                      </span>
                    </label>
                  ))}
                </div>
                <p className="text-xs text-muted-foreground">
                  Optional — the conditions this provider treats.
                </p>
              </div>
            )}
            <Button type="submit" className="w-full" disabled={!valid || (save.isPending || write.busy)}>
              {save.isPending && <Spinner className="size-4 text-primary-foreground" />}
              {existing ? "Save changes" : "Add provider"}
            </Button>
          </fieldset>
          {!existing && <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />}
        </form>
      </DialogContent>
    </Dialog>
    <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      description="Your details stay here while this page is open. Check your saved history before starting a new entry."
      confirmLabel="Leave form" cancelLabel="Keep editing" onConfirm={() => { setConfirmLeave(false); setOpen(false); }} />
    </>
  );
}
